using System;
using System.Collections.Generic;
using System.IO;
using System.Diagnostics;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace PocketReplay.Desktop
{
    internal static class UpdateTests
    {
        private const string Repo = "jonathanjoelneptune/sports-big-board";
        private const string Feed = "https://api.github.com/repos/" + Repo + "/releases?per_page=100";
        private static string Hash(byte[] data)
        {
            using (var sha = SHA256.Create())
                return BitConverter.ToString(sha.ComputeHash(data)).Replace("-", "").ToLowerInvariant();
        }

        private static byte[] Package(string folder, bool traversal)
        {
            using (var bytes = new MemoryStream())
            {
                using (var zip = new ZipArchive(bytes, ZipArchiveMode.Create, true))
                {
                    foreach (var path in Directory.GetFiles(folder, "*", SearchOption.AllDirectories))
                    {
                        if (path.EndsWith(".pdb", StringComparison.OrdinalIgnoreCase)) continue;
                        var name = path.Substring(folder.Length + 1).Replace('\\', '/');
                        using (var source = File.OpenRead(path))
                        using (var entry = zip.CreateEntry(name).Open()) source.CopyTo(entry);
                    }
                    if (traversal) zip.CreateEntry("../outside.txt");
                }
                return bytes.ToArray();
            }
        }

        private static void Check(bool ok, string test)
        {
            if (!ok) throw new InvalidOperationException(test);
            Console.WriteLine("PASS " + test);
        }

        // Run only on an isolated Windows runner. Exercise the real, unmodified
        // executable and its startup acknowledgment, without a test-only player mode.
        private static void CheckWindow(string exe)
        {
            var nonce = Guid.NewGuid().ToString("N");
            using (var signal = new EventWaitHandle(false, EventResetMode.ManualReset,
                @"Local\PocketReplay-Start-" + nonce))
            using (var process = Process.Start(new ProcessStartInfo(exe,"left --updated " + nonce) {
                WorkingDirectory = Path.GetDirectoryName(exe), UseShellExecute = false
            }))
            {
                try
                {
                    Check(signal.WaitOne(8000) && !process.HasExited, "updated player opened and confirmed startup");
                    process.WaitForInputIdle(3000);
                    process.Refresh();
                    Check(process.MainWindowHandle != IntPtr.Zero, "updated player has a visible main window");
                }
                finally
                {
                    if (!process.HasExited && (!process.CloseMainWindow() || !process.WaitForExit(5000)))
                    {
                        process.Kill();
                        process.WaitForExit();
                    }
                }
            }
        }

        public static void Main(string[] args)
        {
            var folder = args[0];
            var root = Path.Combine(args[1], "updates");
            var exe = Path.Combine(folder, "PocketReplay.exe");
            var version = Version.Parse(AssemblyName.GetAssemblyName(exe).Version.ToString(3));
            var older = new Version(0, 0, 0);
            var tag = "pocketreplay-desktop-v" + version;
            var name = "PocketReplay-Desktop-" + version + "-win-x64.zip";
            var url = "https://github.com/" + Repo + "/releases/download/" + tag + "/" + name;
            var data = Package(folder, false);
            var files = new Dictionary<string, byte[]>();
            var calls = new List<string>();
            string unexpected = null;
            bool offline = false;
            Task<byte[]> Fetch(Uri uri, int max, CancellationToken token)
            {
                var key = uri.AbsoluteUri;
                calls.Add(key);
                if (offline) throw new IOException("Offline fixture");
                if (!files.ContainsKey(key)) { unexpected = key; throw new IOException(); }
                return Task.FromResult(files[key]);
            }
            string Prepare(Version current) =>
                Updates.PrepareAsync(root, current, Fetch, Console.WriteLine, CancellationToken.None).GetAwaiter().GetResult();

            void Fixture(byte[] zip, bool wrongDigest = false, bool wrongChecksum = false, bool wrongHost = false)
            {
                calls.Clear();
                var bad = new string('0', 64);
                var sidecar = Encoding.ASCII.GetBytes((wrongChecksum ? bad : Hash(zip)) + "  " + name + "\n");
                object Asset(string suffix, byte[] content) => new {
                    name = name + suffix, state = "uploaded", size = content.Length,
                    browser_download_url = (wrongHost ? "https://example.invalid/" + name : url) + suffix,
                    digest = "sha256:" + (wrongDigest && suffix == "" ? bad : Hash(content))
                };
                var assets = new[] { Asset("", zip), Asset(".sha256", sidecar) };
                var releases = new[] {
                    new { tag_name = "other-app-v99.0.0", draft = false, prerelease = false, assets },
                    new { tag_name = tag, draft = false, prerelease = true, assets }
                };
                files[Feed] = Encoding.UTF8.GetBytes(new JavaScriptSerializer().Serialize(releases));
                files[url] = zip;
                files[url + ".sha256"] = sidecar;
            }

            Fixture(data);
            Check(Prepare(version) == null && Prepare(new Version(99,0,0)) == null &&
                  calls.SequenceEqual(new[] { Feed, Feed }), "current and newer installs skip downloads");
            Fixture(data, wrongHost: true);
            Check(Prepare(older) == null && calls.Count == 1, "reject foreign release URLs without fetching");
            Fixture(data, wrongDigest: true);
            Check(Prepare(older) == null, "reject incorrect asset digest");
            Fixture(data, wrongChecksum: true);
            Check(Prepare(older) == null, "reject inconsistent checksum file");
            Fixture(data);
            files[url] = (byte[])data.Clone();
            files[url][0] ^= 1;
            Check(Prepare(older) == null, "reject altered ZIP bytes");
            Fixture(Package(folder, true));
            Check(Prepare(older) == null && !Directory.GetFiles(args[1], "outside.txt", SearchOption.AllDirectories).Any(),
                  "reject unsafe ZIP paths");
            Fixture(data);
            var staged = Prepare(older);
            Check(staged != null && File.ReadAllBytes(exe).SequenceEqual(File.ReadAllBytes(staged)) &&
                  Updates.Cached(root, older) == null, "stage exact Windows build before activation");
            if (Environment.GetEnvironmentVariable("GITHUB_ACTIONS") == "true") CheckWindow(staged);
            Updates.Activate(root, staged);
            Check(Updates.Cached(root, older) == staged && Updates.Cached(root, version) == null,
                  "activate once and avoid a relaunch loop");
            var replacement = Prepare(older);
            Updates.Activate(root, replacement);
            Check(Updates.Cached(root, older) == replacement, "replace activation receipt");
            File.AppendAllText(replacement, "corrupt");
            Check(Updates.Cached(root, older) == staged, "recover previous valid build");
            offline = true;
            Check(Prepare(version) == null && Updates.Cached(root, older) == staged, "offline startup preserves active build");
            File.AppendAllText(staged, "corrupt");
            Check(Updates.Cached(root, older) == null, "reject corrupted cached executable");
            Check(unexpected == null, "all requests confined to expected release endpoints");

            if (version.ToString() == "0.7.2" && Environment.GetEnvironmentVariable("GITHUB_ACTIONS") == "true")
            {
                // Test the initial migration with the published preview. Only allow
                // the exact archive already verified at the 0.7.1 release.
                System.Net.ServicePointManager.SecurityProtocol = System.Net.SecurityProtocolType.Tls12;
                using (var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(25)))
                {
                    async Task<byte[]> Published(Uri uri, int limit, CancellationToken token)
                    {
                        var payload = await Updates.Fetch(uri, limit, token);
                        if (uri.AbsoluteUri == Feed)
                        {
                            var json = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };
                            var releases = json.Deserialize<Dictionary<string, object>[]>(Encoding.UTF8.GetString(payload));
                            return Encoding.UTF8.GetBytes(json.Serialize(releases.Where(r =>
                                (string)r["tag_name"] == "pocketreplay-desktop-v0.7.1").ToArray()));
                        }
                        if (uri.AbsolutePath.EndsWith(".zip", StringComparison.Ordinal) &&
                            Hash(payload) != "2031629daa3ec06e1327f3d675fff70be43587348a04a2c686f2e1a7f5b5a05a")
                            throw new InvalidDataException();
                        return payload;
                    }
                    var live = Updates.PrepareAsync(Path.Combine(args[1], "github"), older,
                        Published, Console.WriteLine, timeout.Token).GetAwaiter().GetResult();
                    Check(live != null, "GitHub release discovery, redirects, checksums and Windows self-test");
                }
            }
        }
    }
}
