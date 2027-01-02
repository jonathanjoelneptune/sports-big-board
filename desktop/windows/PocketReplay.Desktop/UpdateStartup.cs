using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Principal;
using System.Threading;
using System.Threading.Tasks;

namespace PocketReplay.Desktop
{
    internal static class UpdateStartup
    {
        private const string Handshake = @"Local\PocketReplay-Start-";
        private static readonly string Root = Path.Combine(Program.Home, "Updates");
        internal static readonly Version Version = new Version(
            Assembly.GetExecutingAssembly().GetName().Version.ToString(3));
        // Never launch a per-user cached executable with elevated privileges.
        private static bool AllowUpdates()
        {
            try
            {
                using (var identity = WindowsIdentity.GetCurrent())
                    return !new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator);
            }
            catch (Exception) { return false; }
        }

        private static bool justUpdated;
        private static string signal;

        internal static string Side(string value)
        {
            switch ((value ?? "").ToLowerInvariant())
            {
                case "left": return "left";
                case "right": return "right";
                case "full": return "full";
                case "free": return "free";
                default: return "auto";
            }
        }

        // A shortcut can keep pointing to the original extracted executable.
        // On subsequent launches, the active build owns the next network check.
        internal static bool Forward(string side, string[] args)
        {
            Guid id;
            if (args.Length == 3 && (args[1] == "--active" || args[1] == "--updated") &&
                Guid.TryParseExact(args[2], "N", out id))
            {
                signal = Handshake + id.ToString("N");
                justUpdated = args[1] == "--updated";
                return false;
            }
            if (!AllowUpdates()) return false;
            var cached = Updates.Cached(Root, Version);
            return cached != null && Launch(cached, side, false);
        }

        internal static void Acknowledge()
        {
            if (signal == null) return;
            try { using (var handle = EventWaitHandle.OpenExisting(signal)) handle.Set(); }
            catch (WaitHandleCannotBeOpenedException) { }
            signal = null;
        }

        private static bool Launch(string exe, string side, bool updated)
        {
            try
            {
                string nonce = Guid.NewGuid().ToString("N");
                var args = Side(side) + (updated ? " --updated " : " --active ") + nonce;
                using (var ready = new EventWaitHandle(false, EventResetMode.ManualReset, Handshake + nonce))
                using (var process = Process.Start(new ProcessStartInfo(exe, args) {
                    UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(exe)
                }))
                {
                    if (process == null) return false;
                    // A successful Process.Start alone does not guarantee a usable window.
                    for (int i = 0; i < 80; ++i)
                    {
                        if (ready.WaitOne(100)) return true;
                        if (process.HasExited) return false;
                    }
                    if (!process.HasExited) process.Kill();
                }
            }
            catch (Exception) { /* Stay in the working copy if Windows refuses the launch. */ }
            return false;
        }

        internal static async Task<bool> CheckAsync(string side, Action<string> report, CancellationToken closed)
        {
            if (justUpdated || !AllowUpdates()) return false;
            try
            {
                Directory.CreateDirectory(Root);
                // Parallel launches may play independently, but only one may install.
                using (var gate = new FileStream(Path.Combine(Root,"check.lock"), FileMode.OpenOrCreate,
                    FileAccess.ReadWrite, FileShare.None))
                using (var timeout = CancellationTokenSource.CreateLinkedTokenSource(closed))
                {
                    timeout.CancelAfter(TimeSpan.FromSeconds(22));
                    report("Checking GitHub for updates…");
                    var progress = new Progress<string>(s => { if (!timeout.IsCancellationRequested) report(s); });
                    var token = timeout.Token;
                    var prepare = Task.Run(() => Updates.PrepareAsync(Root, Version, Updates.Fetch,
                        ((IProgress<string>)progress).Report, token));
                    if (await Task.WhenAny(prepare,Task.Delay(22500,closed)) != prepare) return false;
                    var exe = await prepare;
                    if (exe == null || token.IsCancellationRequested) return false;
                    report("Starting the updated player…");
                    if (!await Task.Run(() => Launch(exe, side, true))) return false;
                    // The new window is already open. A receipt error should not
                    // cause a second player to open over it.
                    try { Updates.Activate(Root, exe); } catch (IOException) { } catch (UnauthorizedAccessException) { }
                    return true;
                }
            }
            catch (Exception) { return false; }
        }
    }
}
