@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PLAYER=https://jonathanjoelneptune.github.io/sports-big-board/ui/pocketreplay/"
set "APPDATA_DIR=%LOCALAPPDATA%\PocketReplay"
set "SBB_SIDE=auto"
if /i "%~1"=="right" set "SBB_SIDE=right"
if /i "%~1"=="left" set "SBB_SIDE=left"
if /i "%~1"=="free" set "SBB_SIDE=free"
set "SBB_LAUNCHER=%~f0"

for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LOCALAPPDATA%") do (
    if exist "%%~D\Microsoft\Edge\Application\msedge.exe" (
        set "SBB_BROWSER=%%~D\Microsoft\Edge\Application\msedge.exe"
        set "SBB_PROFILE=%APPDATA_DIR%\msedge"
        goto launch
    )
)
for %%D in ("%ProgramFiles%" "%ProgramFiles(x86)%" "%LOCALAPPDATA%") do (
    if exist "%%~D\Google\Chrome\Application\chrome.exe" (
        set "SBB_BROWSER=%%~D\Google\Chrome\Application\chrome.exe"
        set "SBB_PROFILE=%APPDATA_DIR%\chrome"
        goto launch
    )
)

echo Could not start Microsoft Edge or Google Chrome.
echo You can open the sports player in a browser at
echo %PLAYER%
pause
exit /b 1

:launch
rem Read this whole block before the helper can replace the command file.
rem Never read more batch lines after the replacement.
(
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command ^
        "$ErrorActionPreference='Stop'; try {" ^
        "$file=[IO.File]::ReadAllText($env:SBB_LAUNCHER);" ^
        "$source=($file -split '(?m)^::WindowHelper\r?$',2)[1];" ^
        "Add-Type -TypeDefinition $source -ReferencedAssemblies 'System.dll','System.Management.dll','System.Net.Http.dll','System.Web.Extensions.dll';" ^
        "[PocketWindow]::Run($env:SBB_LAUNCHER,$file,$env:SBB_BROWSER,$env:SBB_PROFILE,$env:PLAYER,$env:SBB_SIDE); exit 0" ^
        "} catch { Write-Host $_.Exception.Message; exit 1 }"
    if errorlevel 1 (
        echo Opening Sports Big Board with normal browser placement.
        start "" "%SBB_BROWSER%" --no-first-run --no-default-browser-check --user-data-dir="%SBB_PROFILE%" --app="%PLAYER%"
        if errorlevel 1 exit /b 1
    )
    exit /b 0
)

::WindowHelper
using System.CodeDom.Compiler;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Management;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public static class PocketWindow {
    // The batch loader above is fixed. Bump this release number for every update.
    public const string Release = "1.0.0";
    const string RepositoryFile = "desktop/windows/Start Sports Big Board.cmd";
    const string Endpoint = "https://api.github.com/repos/jonathanjoelneptune/sports-big-board/contents/desktop/windows/Start%20Sports%20Big%20Board.cmd?ref=main";
    const int MaxBytes = 128 * 1024;
    const string Marker = "::WindowHelper\n";
    const string EndMarker = "// End Sports Big Board launcher";
    // CodeDOM's default search path differs from Windows PowerShell's.
    // Use the exact framework assemblies that compiled the installed copy.
    static readonly string[] References = {
        typeof(Uri).Assembly.Location, typeof(ManagementObject).Assembly.Location,
        typeof(HttpClient).Assembly.Location, typeof(JavaScriptSerializer).Assembly.Location
    };

    // This is the only network request. No credentials, redirects or secondary URLs.
    static string ReadGitHub() {
        ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
        using (var client = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false })) {
            client.DefaultRequestHeaders.UserAgent.ParseAdd("SportsBigBoard-Windows/" + Release);
            client.DefaultRequestHeaders.Accept.ParseAdd("application/vnd.github+json");
            client.MaxResponseContentBufferSize = MaxBytes * 2;
            client.Timeout = TimeSpan.FromSeconds(4);
            var response = client.GetStringAsync(Endpoint);
            if (!response.Wait(4000)) throw new TimeoutException("GitHub timeout");
            return response.Result;
        }
    }

    static string BlobId(byte[] bytes) {
        // GitHub Contents returns the Git blob ID over the header and exact bytes.
        byte[] header = Encoding.ASCII.GetBytes("blob " + bytes.Length + "\0");
        using (var hash = SHA1.Create()) {
            hash.TransformBlock(header, 0, header.Length, header, 0);
            hash.TransformFinalBlock(bytes, 0, bytes.Length);
            return BitConverter.ToString(hash.Hash).Replace("-", "").ToLowerInvariant();
        }
    }

    static string CheckResponse(string json) {
        var doc = new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(json);
        if ((string)doc["type"] != "file" || (string)doc["path"] != RepositoryFile ||
            (string)doc["encoding"] != "base64") throw new InvalidDataException("Unexpected GitHub file");
        byte[] bytes = Convert.FromBase64String((string)doc["content"]);
        if (bytes.Length == 0 || bytes.Length > MaxBytes || bytes.Length != (int)doc["size"] ||
            BlobId(bytes) != (string)doc["sha"]) throw new InvalidDataException("Incomplete GitHub file");
        foreach (byte b in bytes) {
            if ((b < 32 && b != 9 && b != 10 && b != 13) || b > 126)
                throw new InvalidDataException("Unexpected launcher encoding");
        }
        return Encoding.ASCII.GetString(bytes).Replace("\r\n", "\n");
    }

    // Compile the new helper separately, without replacing the running assembly.
    // Only a compatible entry point can become the installed launcher.
    static Action<string,string,string,string> Compile(string source, out Version version) {
        using (var compiler = new Microsoft.CSharp.CSharpCodeProvider()) {
            var options = new CompilerParameters(References) { GenerateInMemory = true };
            var result = compiler.CompileAssemblyFromSource(options, source);
            if (result.Errors.HasErrors) throw new InvalidDataException("Launcher failed compilation: " + result.Errors[0].ErrorText);
            var type = result.CompiledAssembly.GetType("PocketWindow", true);
            version = new Version((string)type.GetField("Release").GetRawConstantValue());
            return (Action<string,string,string,string>)Delegate.CreateDelegate(
                typeof(Action<string,string,string,string>), type.GetMethod("Open"));
        }
    }

    static Action<string,string,string,string> CheckForUpdate(string path, string installed) {
        string candidate = CheckResponse(ReadGitHub());
        installed = installed.Replace("\r\n", "\n");
        if (installed == candidate) {
            Console.WriteLine("Launcher " + Release + " is up to date.");
            return Open;
        }
        int cut = installed.IndexOf(Marker, StringComparison.Ordinal);
        if (cut < 0 || !candidate.StartsWith(installed.Substring(0, cut + Marker.Length), StringComparison.Ordinal) ||
            !candidate.TrimEnd().EndsWith(EndMarker, StringComparison.Ordinal))
            throw new InvalidDataException("Incompatible or incomplete launcher");
        string source = candidate.Substring(cut + Marker.Length);
        var match = Regex.Match(source, @"(?m)^    public const string Release = ""([0-9]+\.[0-9]+\.[0-9]+)"";$");
        if (!match.Success) throw new InvalidDataException("Missing launcher version");
        var next = new Version(match.Groups[1].Value);
        if (next <= new Version(Release)) {
            Console.WriteLine("Keeping launcher " + Release + ".");
            return Open;
        }
        Version compiled;
        var start = Compile(source, out compiled);
        if (compiled != next) throw new InvalidDataException("Launcher version mismatch");

        // Same-directory replace keeps the shortcut stable. If a second launch won
        // the race, never overwrite its result or a manual edit made during fetch.
        string stage = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        string backup = path + ".bak";
        using (var gate = new FileStream(path + ".update-lock", FileMode.CreateNew,
               FileAccess.Write, FileShare.None, 1, FileOptions.DeleteOnClose)) {
            if (File.ReadAllText(path).Replace("\r\n", "\n") != installed) return Open;
            try {
                File.WriteAllText(stage, candidate.Replace("\n", "\r\n"), Encoding.ASCII);
                File.Replace(stage, path, backup);
            } catch {
                if (!File.Exists(path) && File.Exists(backup)) File.Copy(backup, path);
                throw;
            } finally {
                if (File.Exists(stage)) File.Delete(stage);
            }
        }
        Console.WriteLine("Updated launcher " + Release + " to " + next + ".");
        return start;
    }

    public static void Run(string path, string installed, string browser, string profile, string url, string side) {
        Action<string,string,string,string> start = Open;
        try {
            Console.WriteLine("Checking GitHub for Sports Big Board launcher updates...");
            start = CheckForUpdate(path, installed);
        } catch (Exception e) {
            Console.WriteLine("Update unavailable. Using installed launcher " + Release + ". " + e.GetBaseException().Message);
        }
        start(browser, profile, url, side);
    }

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
            if (side == "free" || targets.Count != 1) return;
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
// End Sports Big Board launcher
