@echo off
setlocal DisableDelayedExpansion
set "PLAYER=https://jonathanjoelneptune.github.io/sports-big-board/ui/pocketreplay/"
set "APPDATA_DIR=%LOCALAPPDATA%\PocketReplay"
set "SBB_SIDE=auto"
if /i "%~1"=="right" set "SBB_SIDE=right"
if /i "%~1"=="left" set "SBB_SIDE=left"
if /i "%~1"=="free" set "SBB_SIDE=free"
set "SBB_LAUNCHER=%~f0"

for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LOCALAPPDATA%") do (
    if exist "%%~D\Microsoft\Edge\Application\msedge.exe" (
        call :open "%%~D\Microsoft\Edge\Application\msedge.exe" msedge
        if not errorlevel 1 exit /b 0
    )
)
for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LOCALAPPDATA%") do (
    if exist "%%~D\Google\Chrome\Application\chrome.exe" (
        call :open "%%~D\Google\Chrome\Application\chrome.exe" chrome
        if not errorlevel 1 exit /b 0
    )
)

echo Could not start Microsoft Edge or Google Chrome.
echo You can open the sports player in a browser at
echo %PLAYER%
pause
exit /b 1

:open
set "SBB_BROWSER=%~1"
set "SBB_PROFILE=%APPDATA_DIR%\%~2"
if "%SBB_SIDE%"=="free" goto ordinary
rem Compile only the local window helper below. If unavailable, open normally.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command ^
    "$ErrorActionPreference='Stop'; try {" ^
    "$source=([IO.File]::ReadAllText($env:SBB_LAUNCHER) -split '(?m)^::WindowHelper\r?$',2)[1];" ^
    "Add-Type -TypeDefinition $source -ReferencedAssemblies 'System.dll','System.Management.dll';" ^
    "[PocketWindow]::Open($env:SBB_BROWSER,$env:SBB_PROFILE,$env:PLAYER,$env:SBB_SIDE)" ^
    "} catch { exit 1 }"
if not errorlevel 1 exit /b 0
:ordinary
start "" "%SBB_BROWSER%" --no-first-run --no-default-browser-check --user-data-dir="%SBB_PROFILE%" --app="%PLAYER%"
exit /b %errorlevel%

::WindowHelper
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Management;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public static class PocketWindow {
    [StructLayout(LayoutKind.Sequential)]
    struct Rect { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)]
    struct MonitorInfo { public int Size; public Rect Screen, Work; public int Flags; }
    delegate bool MonitorProc(IntPtr monitor, IntPtr dc, IntPtr bounds, IntPtr data);
    delegate bool WindowProc(IntPtr hwnd, IntPtr data);
    [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] static extern bool EnumDisplayMonitors(IntPtr dc, IntPtr clip, MonitorProc visit, IntPtr data);
    [DllImport("user32.dll", EntryPoint="GetMonitorInfoW", ExactSpelling=true)] static extern bool GetMonitorInfo(IntPtr monitor, ref MonitorInfo info);
    [DllImport("user32.dll")] static extern bool EnumWindows(WindowProc visit, IntPtr data);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool IsZoomed(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool ShowWindowAsync(IntPtr hwnd, int state);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr hwnd, StringBuilder text, int count);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out int pid);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr hwnd, out Rect bounds);
    [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr hwnd, int attribute, out Rect bounds, int size);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int width, int height, uint flags);

    // Chromium can hand the launch off to an already-running profile.
    static bool OwnsWindow(int pid, int launched, string profile) {
        if (pid == launched) return true;
        try {
            using (var process = new ManagementObject("Win32_Process.Handle='" + pid + "'")) {
                process.Options.Timeout = TimeSpan.FromSeconds(2);
                string args = " " + (string)process["CommandLine"] + " ";
                return args.Replace("\"", "").IndexOf(" --user-data-dir=" + profile + " ",
                    StringComparison.OrdinalIgnoreCase) >= 0;
            }
        } catch { return false; }
    }

    static void Place(IntPtr hwnd, MonitorInfo monitor, string side) {
        const int ExtendedFrameBounds = 9, Restore = 9;
        const uint NoZOrder = 4, NoActivate = 16, AsyncWindowPos = 0x4000;
        if (IsZoomed(hwnd)) ShowWindowAsync(hwnd, Restore);
        Rect screen = monitor.Screen;
        int half = (screen.Right - screen.Left) / 2;
        // A move across monitors can change the border thickness on the first pass.
        for (int attempt = 0; attempt < 5; attempt++) {
            Thread.Sleep(120);
            Rect frame, outer;
            if (IsZoomed(hwnd) || !GetWindowRect(hwnd, out outer) ||
                DwmGetWindowAttribute(hwnd, ExtendedFrameBounds, out frame, Marshal.SizeOf(typeof(Rect))) != 0) continue;
            if (frame.Right <= frame.Left || frame.Bottom <= frame.Top) continue;
            if (side == "auto") {
                int cx = (frame.Left + frame.Right) / 2, cy = (frame.Top + frame.Bottom) / 2;
                side = cx > screen.Left + half && cx < screen.Right && cy >= screen.Top && cy < screen.Bottom ? "right" : "left";
            }
            int left = screen.Left + (side == "right" ? half : 0);
            int top = monitor.Work.Top, height = monitor.Work.Bottom - top;
            if (frame.Left == left && frame.Right == left + half && frame.Top == top && frame.Bottom == top + height) return;
            // SetWindowPos includes the invisible resize border. The visible frame
            // must stop at the exact physical midpoint, including at 125% scaling.
            int x = left + outer.Left - frame.Left;
            int y = top + outer.Top - frame.Top;
            int width = half + (outer.Right - outer.Left) - (frame.Right - frame.Left);
            int totalHeight = height + (outer.Bottom - outer.Top) - (frame.Bottom - frame.Top);
            SetWindowPos(hwnd, IntPtr.Zero, x, y, width, totalHeight, NoZOrder | NoActivate | AsyncWindowPos);
        }
    }

    public static void Open(string browser, string profile, string url, string side) {
        // Per-monitor V2 keeps screen, client and DWM coordinates in physical pixels.
        IntPtr prior = SetThreadDpiAwarenessContext(new IntPtr(-4));
        if (prior == IntPtr.Zero) throw new InvalidOperationException();
        var targets = new List<MonitorInfo>();
        EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, delegate(IntPtr h, IntPtr dc, IntPtr rect, IntPtr data) {
            var info = new MonitorInfo { Size = Marshal.SizeOf(typeof(MonitorInfo)) };
            if (GetMonitorInfo(h, ref info) && info.Screen.Right - info.Screen.Left == 2560 &&
                info.Screen.Bottom - info.Screen.Top == 720) targets.Add(info);
            return true;
        }, IntPtr.Zero);

        var existing = new List<IntPtr>();
        EnumWindows(delegate(IntPtr h, IntPtr data) { existing.Add(h); return true; }, IntPtr.Zero);
        string args = "--no-first-run --no-default-browser-check --user-data-dir=\"" + profile + "\" --app=\"" + url + "\"";
        var started = Process.Start(new ProcessStartInfo(browser, args) { UseShellExecute = false });
        // Once the browser starts, placement failure must not launch a second player.
        try {
            if (targets.Count != 1) return;
            int pid = started.Id;
            var timer = Stopwatch.StartNew();
            while (timer.ElapsedMilliseconds < 8000) {
                IntPtr player = IntPtr.Zero;
                EnumWindows(delegate(IntPtr h, IntPtr data) {
                    if (existing.Contains(h) || !IsWindowVisible(h)) return true;
                    var title = new StringBuilder(256);
                    GetWindowText(h, title, title.Capacity);
                    if (!title.ToString().StartsWith("PocketReplay", StringComparison.OrdinalIgnoreCase)) return true;
                    int owner;
                    GetWindowThreadProcessId(h, out owner);
                    if (OwnsWindow(owner, pid, profile)) { player = h; return false; }
                    existing.Add(h);
                    return true;
                }, IntPtr.Zero);
                if (player != IntPtr.Zero) { Place(player, targets[0], side); return; }
                Thread.Sleep(150);
            }
        } catch (Exception e) { Console.Error.WriteLine("Could not position PocketReplay: " + e.Message); }
        finally { SetThreadDpiAwarenessContext(prior); }
    }
}
