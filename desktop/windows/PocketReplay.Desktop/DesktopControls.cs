using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace PocketReplay.Desktop
{
    internal sealed partial class PlayerForm
    {
        private const int WM_HOTKEY = 0x0312, WM_DISPLAYCHANGE = 0x007E, WM_POWERBROADCAST = 0x0218;
        private const uint CtrlAltNoRepeat = 0x0002 | 0x0001 | 0x4000;
        private static readonly (Keys Key, string Command)[] Shortcuts = {
            (Keys.Space, "play"), (Keys.Left, "prev"), (Keys.Right, "next"), (Keys.Up, "up"),
            (Keys.Down, "down"), (Keys.M, "mute"), (Keys.J, "replay")
        };
        private readonly HashSet<int> registered = new HashSet<int>();
        private bool shortcutsRequested, gaming, highQos;
        private Placement placement;
        private string startupLayout = "auto";
        private static string LayoutFile => Path.Combine(Program.Home, "WindowLayout.txt");

        [DllImport("user32.dll")]
        private static extern bool RegisterHotKey(IntPtr handle, int id, uint modifiers, uint key);

        [DllImport("user32.dll")]
        private static extern bool UnregisterHotKey(IntPtr handle, int id);

        // Request responsive scheduling only for this window's UI thread.
        // Leave WebView2, other processes and system power plans alone.
        [StructLayout(LayoutKind.Sequential)]
        private struct ThrottlingState { public uint Version, ControlMask, StateMask; }

        [DllImport("kernel32.dll")]
        private static extern IntPtr GetCurrentThread();

        [DllImport("kernel32.dll")]
        private static extern bool SetThreadInformation(IntPtr thread, int kind, ref ThrottlingState state, int size);

        private static bool SetGamingHint(bool enable)
        {
            const int ThreadPowerThrottling = 3;
            const uint ExecutionSpeed = 1;
            var state = new ThrottlingState { Version = 1, ControlMask = enable ? ExecutionSpeed : 0, StateMask = 0 };
            try { return SetThreadInformation(GetCurrentThread(), ThreadPowerThrottling, ref state, Marshal.SizeOf<ThrottlingState>()); }
            catch (EntryPointNotFoundException) { return false; }
        }

        private void PlaceWindow(string side)
        {
            placement = new Placement(this, side);
            // Cache just the layout to position the update banner correctly
            // before WebView2 loads the profile's authoritative preferences.
            if (!Program.Probe)
            {
                try
                {
                    if (File.Exists(LayoutFile))
                        startupLayout = UpdateStartup.Side(File.ReadAllText(LayoutFile));
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
            placement.Apply(startupLayout);
            placement.AvailabilityChanged += RefreshDesktopStatus;
        }

        private void ApplyDesktop(string[] args)
        {
            if (Program.Probe || closing.IsCancellationRequested) return;
            gaming = args[2] == "1";
            if (gaming != highQos && SetGamingHint(gaming)) highQos = gaming;
            shortcutsRequested = args[3] == "1";
            placement.Apply(args[4]);
            if (args[4] != startupLayout)
            {
                startupLayout = args[4];
                try { File.WriteAllText(LayoutFile, startupLayout); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
            TopMost = args[5] == "1";
            RefreshDesktopStatus();
        }

        private void SetShortcuts(bool enabled)
        {
            Bind(registered, enabled,
                i => RegisterHotKey(Handle, i + 1, CtrlAltNoRepeat, (uint)Shortcuts[i].Key),
                i => UnregisterHotKey(Handle, i + 1));
        }

        // Register only fixed combinations. A busy combination stays with
        // its owner. There is no global keyboard hook.
        private static void Bind(HashSet<int> active, bool enabled, Func<int,bool> acquire, Action<int> release)
        {
            for (int i = 0; i < Shortcuts.Length; ++i)
            {
                if (!enabled)
                {
                    if (active.Remove(i)) release(i);
                }
                else if (!active.Contains(i) && acquire(i)) active.Add(i);
            }
        }

        internal static void TestDesktopShortcuts()
        {
            // Exercise conflicts, retries and idempotent release without
            // reserving global keys during a self-test on someone's computer.
            var active = new HashSet<int>();
            var owned = new HashSet<int>();
            int busy = 1;
            bool Acquire(int i) => i != busy && owned.Add(i);
            void Release(int i)
            {
                if (!owned.Remove(i)) throw new InvalidOperationException("Released an unowned shortcut.");
            }
            Bind(active, true, Acquire, Release);
            if (active.Count != Shortcuts.Length - 1 || active.Contains(busy) || !active.SetEquals(owned))
                throw new InvalidOperationException("Shortcut conflict handling failed.");
            busy = -1;
            Bind(active, true, Acquire, Release);
            if (owned.Count != Shortcuts.Length) throw new InvalidOperationException("Shortcut retry failed.");
            Bind(active, false, Acquire, Release);
            Bind(active, false, Acquire, Release);
            if (active.Count != 0 || owned.Count != 0) throw new InvalidOperationException("Shortcut release failed.");
        }

        private void RefreshDesktopStatus()
        {
            var errors = new List<string>();
            SetShortcuts(shortcutsRequested && watch == null);
            if (shortcutsRequested && watch != null)
                errors.Add("Global shortcuts pause on the YouTube Watch page.");
            else if (shortcutsRequested && registered.Count < Shortcuts.Length)
            {
                var missing = new List<string>();
                for (int i = 0; i < Shortcuts.Length; ++i)
                    if (!registered.Contains(i)) missing.Add("Ctrl+Alt+" + Shortcuts[i].Key);
                errors.Add("Windows could not register " + string.Join(", ", missing) + ".");
            }
            if (gaming && !highQos) errors.Add("Windows scheduling hint unavailable. In-app gaming settings still apply.");
            if (placement.Missing) errors.Add("Connect one 2560 × 720 Xeneon Edge to use this layout.");
            SendDesktop("desktopStatus|" + string.Join(" ", errors));
        }

        private void StopDesktop()
        {
            placement?.Dispose();
            placement = null;
            shortcutsRequested = false;
            SetShortcuts(false);
            if (highQos) SetGamingHint(false);
        }

        private void SendDesktop(string message)
        {
            if (IsDisposed || Disposing || closing.IsCancellationRequested || accountBar.Visible) return;
            try
            {
                var core = app.CoreWebView2;
                if (core != null && Policy.IsApp(core.Source)) core.PostWebMessageAsString(message);
            }
            catch (InvalidOperationException) { /* The browser closed during delivery. */ }
            catch (COMException) { /* Renderer failure is handled by ProcessFailed. */ }
        }

        protected override void WndProc(ref Message message)
        {
            var value = unchecked((int)message.WParam.ToInt64());
            if (message.Msg == WM_HOTKEY && registered.Contains(value-1))
            {
                if (watch == null && shortcutsRequested) SendDesktop("shortcut|" + Shortcuts[value-1].Command);
                return;
            }
            base.WndProc(ref message);
            // Resume from critical sleep, user resume and automatic resume.
            if (message.Msg == WM_DISPLAYCHANGE ||
                (message.Msg == WM_POWERBROADCAST && (value == 6 || value == 7 || value == 18)))
                placement?.Recover();
        }
    }
}
