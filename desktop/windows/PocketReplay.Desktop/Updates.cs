using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace PocketReplay.Desktop
{
    // The app is a portable entry point. Verified builds live beside one another
    // in the user's own folder. A failed update never overwrites a working EXE.
    internal static class Updates
    {
        private const string Repo = "jonathanjoelneptune/sports-big-board";
        private const string Tag = "pocketreplay-desktop-v";
        private const int MaxZip = 16 * 1024 * 1024;
        private const int MaxExpanded = 48 * 1024 * 1024;
        private static readonly Uri Feed = new Uri("https://api.github.com/repos/" + Repo + "/releases?per_page=100");
        private static readonly string[] Files = {
            "PocketReplay.exe", "PocketReplay.exe.config", "Microsoft.Web.WebView2.Core.dll",
            "Microsoft.Web.WebView2.WinForms.dll", "Microsoft.Web.WebView2.Wpf.dll",
            "WebView2Loader.dll", "runtimes/win-x64/native/WebView2Loader.dll",
            "WebView2-LICENSE.txt", "WebView2-NOTICE.txt", "README.md", "Test-NBA.cmd", "Test-Studio.cmd"
        };

        private sealed class Asset
        {
            public string name { get; set; }
            public string state { get; set; }
            public string browser_download_url { get; set; }
            public string digest { get; set; }
            public long size { get; set; }
        }

        private sealed class Release
        {
            public string tag_name { get; set; }
            public bool? draft { get; set; }
            public Asset[] assets { get; set; }
        }

        private static bool Trusted(Uri url)
        {
            if (!url.IsAbsoluteUri || url.Scheme != Uri.UriSchemeHttps ||
                !url.IsDefaultPort || url.UserInfo.Length != 0) return false;
            return url.Host == "api.github.com" || url.Host == "github.com" ||
                url.Host == "release-assets.githubusercontent.com" || url.Host == "objects.githubusercontent.com";
        }

        internal static async Task<byte[]> Fetch(Uri url, int limit, CancellationToken token)
        {
            using (var client = new HttpClient(new HttpClientHandler {
                AllowAutoRedirect = false, UseCookies = false, UseDefaultCredentials = false
            }))
            {
                client.DefaultRequestHeaders.UserAgent.ParseAdd("PocketReplay-Desktop/" +
                    Assembly.GetExecutingAssembly().GetName().Version.ToString(3));
                client.MaxResponseContentBufferSize = Math.Max(limit, 65536);
                for (int redirects = 0; redirects <= 3 && Trusted(url); ++redirects)
                {
                    using (var response = await client.GetAsync(url, token).ConfigureAwait(false))
                    {
                        if (response.StatusCode == HttpStatusCode.OK)
                            return await response.Content.ReadAsByteArrayAsync().ConfigureAwait(false);
                        var code = (int)response.StatusCode;
                        if ((code != 301 && code != 302 && code != 303 && code != 307 && code != 308) ||
                            response.Headers.Location == null) break;
                        url = new Uri(url, response.Headers.Location);
                    }
                }
            }
            throw new IOException("Release unavailable");
        }

        private static Version Parse(string text)
        {
            Version version;
            return Version.TryParse(text, out version) && version.Build >= 0 && version.Revision == -1 &&
                version.ToString(3) == text ? version : null;
        }

        private static Asset Find(Release release, string name, int max)
        {
            var url = "https://github.com/" + Repo + "/releases/download/" + release.tag_name + "/" + name;
            var matches = release.assets.Where(a => a != null && a.name == name).ToArray();
            if (matches.Length != 1) return null;
            var asset = matches[0];
            return asset.browser_download_url == url && asset.state == "uploaded" &&
                asset.size > 0 && asset.size <= max && Regex.IsMatch(asset.digest ?? "", @"\Asha256:[0-9a-f]{64}\z")
                ? asset : null;
        }

        private static string Hash(Stream data)
        {
            using (var hash = SHA256.Create())
                return BitConverter.ToString(hash.ComputeHash(data)).Replace("-", "").ToLowerInvariant();
        }

        private static void Verify(Asset asset, byte[] bytes)
        {
            using (var data = new MemoryStream(bytes, false))
                if (bytes.Length != asset.size || "sha256:" + Hash(data) != asset.digest)
                    throw new InvalidDataException("Release digest mismatch");
        }

        internal static async Task<string> PrepareAsync(string root, Version current,
            Func<Uri,int,CancellationToken,Task<byte[]>> fetch, Action<string> report, CancellationToken token)
        {
            string staging = null;
            try
            {
                byte[] feed;
                using (var check = CancellationTokenSource.CreateLinkedTokenSource(token))
                {
                    check.CancelAfter(3500);
                    var pending = fetch(Feed, 4 * 1024 * 1024, check.Token);
                    // Some networking stacks can outlive cancellation during DNS lookup.
                    if (await Task.WhenAny(pending, Task.Delay(3600,token)) != pending) return null;
                    feed = await pending;
                }
                var json = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024, RecursionLimit = 32 };
                var releases = json.Deserialize<Release[]>(Encoding.UTF8.GetString(feed));
                Asset zip = null, checksum = null;
                var newest = current;
                foreach (var release in releases)
                {
                    if (release?.draft != false || release.assets == null || release.tag_name == null ||
                        !release.tag_name.StartsWith(Tag, StringComparison.Ordinal)) continue;
                    var version = Parse(release.tag_name.Substring(Tag.Length));
                    if (version == null || version <= newest) continue;
                    var name = "PocketReplay-Desktop-" + version + "-win-x64.zip";
                    var file = Find(release, name, MaxZip);
                    var proof = Find(release, name + ".sha256", 512);
                    if (file == null || proof == null) continue;
                    zip = file;
                    checksum = proof;
                    newest = version;
                }
                if (zip == null) return null;
                token.ThrowIfCancellationRequested();
                report("Downloading PocketReplay " + newest + "…");
                var proofBytes = await fetch(new Uri(checksum.browser_download_url), 512, token);
                Verify(checksum, proofBytes);
                var digest = zip.digest.Substring(7);
                if (Encoding.ASCII.GetString(proofBytes).TrimEnd('\r','\n') != digest + "  " + zip.name)
                    throw new InvalidDataException("Checksum mismatch");
                var archive = await fetch(new Uri(zip.browser_download_url), MaxZip, token);
                Verify(zip, archive);
                token.ThrowIfCancellationRequested();
                report("Checking PocketReplay " + newest + "…");
                staging = Path.Combine(root, newest + "-" + Guid.NewGuid().ToString("N"));
                Directory.CreateDirectory(staging);
                File.WriteAllBytes(Path.Combine(staging,"package.zip"), archive);
                File.WriteAllText(Path.Combine(staging,"digest.txt"), digest);
                var exe = Inspect(staging, newest, digest, true);
                token.ThrowIfCancellationRequested();
                using (var process = Process.Start(new ProcessStartInfo(exe,"--self-test") {
                    UseShellExecute = false, WorkingDirectory = staging, CreateNoWindow = true
                }))
                {
                    if (process == null) throw new IOException();
                    if (!process.WaitForExit(5000)) { process.Kill(); throw new TimeoutException(); }
                    if (process.ExitCode != 0) throw new InvalidDataException("Player self-test failed");
                }
                token.ThrowIfCancellationRequested();
                staging = null;
                return exe;
            }
            catch (Exception)
            {
                report("Update unavailable. Opening your installed version…");
                return null;
            }
            finally
            {
                if (staging != null) try { Directory.Delete(staging, true); } catch (Exception) { }
            }
        }

        // Never use an archive path as an extraction target. Only these known
        // files can be installed, each exactly once, with bounded expanded size.
        private static string Inspect(string folder, Version expected, string digest, bool extract)
        {
            var archive = Path.Combine(folder,"package.zip");
            var exe = Path.Combine(folder, Files[0]);
            using (var file = File.OpenRead(archive))
            {
                if (file.Length > MaxZip || Hash(file) != digest) throw new InvalidDataException();
                file.Position = 0;
                using (var zip = new ZipArchive(file, ZipArchiveMode.Read))
                {
                    if (zip.Entries.Count != Files.Length || zip.Entries.Sum(e => e.Length) > MaxExpanded)
                        throw new InvalidDataException();
                    foreach (var name in Files)
                    {
                        var entry = zip.GetEntry(name);
                        if (entry == null || entry.FullName != name || entry.Length <= 0)
                            throw new InvalidDataException();
                        var path = Path.Combine(folder, name);
                        if (extract)
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(path));
                            using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                            using (var source = entry.Open())
                            {
                                var buffer = new byte[65536];
                                int count;
                                while ((count = source.Read(buffer, 0, buffer.Length)) > 0)
                                {
                                    if (output.Position + count > entry.Length) throw new InvalidDataException();
                                    output.Write(buffer, 0, count);
                                }
                                if (output.Position != entry.Length) throw new InvalidDataException();
                            }
                        }
                        else
                        {
                            using (var installed = File.OpenRead(path))
                            using (var source = entry.Open())
                                if (installed.Length != entry.Length || Hash(installed) != Hash(source))
                                    throw new InvalidDataException();
                        }
                    }
                }
            }
            var assembly = AssemblyName.GetAssemblyName(exe);
            if (assembly.Name != "PocketReplay" || assembly.Version.ToString(3) != expected.ToString(3))
                throw new InvalidDataException("Wrong application or version");
            return exe;
        }

        // A receipt is switched atomically only after the new player starts.
        internal static void Activate(string root, string stagedExe)
        {
            var folder = Path.GetDirectoryName(stagedExe);
            var name = Path.GetFileName(folder);
            var receipt = Path.Combine(root, "active.txt");
            var temp = Path.Combine(root, Guid.NewGuid().ToString("N") + ".tmp");
            File.WriteAllText(temp, name + "\n" + File.ReadAllText(Path.Combine(folder,"digest.txt")));
            if (File.Exists(receipt)) File.Replace(temp,receipt,Path.Combine(root,"previous.txt"));
            else File.Move(temp,receipt);
        }

        internal static string Cached(string root, Version current)
        {
            foreach (var name in new[] { "active.txt", "previous.txt" })
            {
                try
                {
                    var receipt = Path.Combine(root,name);
                    if (!File.Exists(receipt)) continue;
                    var lines = File.ReadAllLines(receipt);
                    if (lines.Length != 2 || !Regex.IsMatch(lines[0], @"\A[0-9]+\.[0-9]+\.[0-9]+-[a-f0-9]{32}\z") ||
                        !Regex.IsMatch(lines[1], @"\A[a-f0-9]{64}\z")) continue;
                    var version = Parse(lines[0].Split('-')[0]);
                    if (version != null && version > current)
                        return Inspect(Path.Combine(root,lines[0]),version,lines[1],false);
                }
                catch (Exception) { /* Try the previous receipt, then the portable copy. */ }
            }
            return null;
        }
    }
}
