using System;
using System.Drawing;
using System.IO;
using System.Threading.Tasks;
using System.Threading;
using System.Windows.Forms;
using System.Runtime.InteropServices;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PocketReplay.Desktop
{
    internal sealed class PlayerForm : Form
    {
        private readonly WebView2 app = NewView();
        private WebView2 watch;
        private CoreWebView2Environment environment;
        private int token;
        private string[] box;
        private bool probing;
        private readonly CancellationTokenSource closing = new CancellationTokenSource();
        private readonly Label banner = new Label {
            Dock = DockStyle.Fill, ForeColor = Color.WhiteSmoke,
            TextAlign = ContentAlignment.MiddleCenter,
            Text = "Opening PocketReplay…"
        };

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int val, int size);

        private static WebView2 NewView() => new WebView2 {
            DefaultBackgroundColor = Color.FromArgb(16,18,20), AllowExternalDrop = false
        };

        internal PlayerForm(string side)
        {
            Text = "PocketReplay Desktop  ·  " + UpdateStartup.Version;
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            AutoScaleMode = AutoScaleMode.None;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(16,18,20);
            ClientSize = new Size(Math.Min(1280, Screen.PrimaryScreen.WorkingArea.Width-24),
                Math.Min(720, Screen.PrimaryScreen.WorkingArea.Height-56));
            MinimumSize = new Size(480,360);
            app.Dock = DockStyle.Fill;
            Controls.Add(app);
            Controls.Add(banner);
            banner.BringToFront();
            Shown += async delegate {
                int dark = 1;
                DwmSetWindowAttribute(Handle,20,ref dark,sizeof(int));
                Placement.Apply(this,side);
                UpdateStartup.Acknowledge();
                if (!Program.Probe)
                {
                    var switched = await UpdateStartup.CheckAsync(side, message => {
                        if (!IsDisposed && !Disposing && banner.Visible) banner.Text = message;
                    }, closing.Token);
                    if (IsDisposed || Disposing) return;
                    if (switched) { Program.Result = 0; Close(); return; }
                    banner.Text = "Opening PocketReplay…";
                }
                await Start();
            };
            app.SizeChanged += delegate { PositionWatch(); };
            FormClosing += delegate { closing.Cancel(); CloseWatch(); };
        }

        private static void Configure(CoreWebView2 core, bool trusted)
        {
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsWebMessageEnabled = trusted;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsZoomControlEnabled = false;
            core.Settings.IsPinchZoomEnabled = false;
            core.Settings.AreBrowserAcceleratorKeysEnabled = false;
            core.NewWindowRequested += (_, e) => e.Handled = true;
            core.LaunchingExternalUriScheme += (_, e) => e.Cancel = true;
            core.DownloadStarting += (_, e) => e.Cancel = true;
            core.PermissionRequested += (_, e) => {
                // WebView2 includes normal audio/video playback among permission
                // requests. Scope that permission to each request in this app.
                e.SavesInProfile = false;
                bool media = e.PermissionKind == CoreWebView2PermissionKind.Autoplay &&
                             Policy.MediaOrigin(e.Uri);
                if (e.PermissionKind == CoreWebView2PermissionKind.Autoplay)
                    Program.Log("Media start " + (trusted ? "app" : "watch") + (media ? " allowed" : " denied"));
                e.State = media ? CoreWebView2PermissionState.Allow : CoreWebView2PermissionState.Deny;
            };
        }

        private void Error(string message)
        {
            if (IsDisposed || Disposing) return;
            Program.Log("FAILED SETUP " + message);
            if (Program.Probe) { Program.Result = 1; Close(); return; }
            CloseWatch();
            banner.Text = message + "\nClose and reopen PocketReplay to retry.";
            banner.Visible = true;
            banner.BringToFront();
        }

        private async Task Start()
        {
            try
            {
                // Keep the existing app-specific directory across patch releases.
                // WebView2 owns site data. Never read or copy a browser session.
                environment = await CoreWebView2Environment.CreateAsync(null,
                    Path.Combine(Program.Home,Program.Probe ? "TestProfile" : "Profile"));
                if (IsDisposed) return;
                await app.EnsureCoreWebView2Async(environment);
                if (IsDisposed) return;
                var core = app.CoreWebView2;
                Configure(core,true);
                core.NavigationStarting += (_, e) => {
                    if (!Policy.IsApp(e.Uri)) { e.Cancel = true; return; }
                    CloseWatch();
                };
                core.WebMessageReceived += MessageFromApp;
                core.ProcessFailed += (_, e) => {
                    if (!IsDisposed && (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                        e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited))
                        BeginInvoke((Action)(() => Error("The PocketReplay player stopped.")));
                };
                core.NavigationCompleted += async (_, e) => {
                    if (IsDisposed || e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
                    if (!e.IsSuccess || !Policy.IsApp(core.Source)) {
                        BeginInvoke((Action)(() => Error("Could not open PocketReplay. Check your connection.")));
                        return;
                    }
                    try
                    {
                        if (await core.ExecuteScriptAsync("!!(window.PocketDesktop && window.PocketStage)") != "true")
                        {
                            Error("The desktop player is unavailable. Check for an updated build.");
                            return;
                        }
                        if (IsDisposed) return;
                        banner.Visible = false;
                        app.Focus();
                        Program.Result = 0;
                        if (Program.Probe && !probing)
                        {
                            probing = true;
                            Program.Result = 1;
                            Program.Result = Program.Studio
                                ? await StudioProbe.Run(app, () => watch, Program.Log)
                                : await NbaProbe.Run(app, () => watch, Program.Log);
                            if (!IsDisposed) Close();
                        }
                    }
                    catch (Exception ex) { Error("Player initialization failed (" + ex.GetType().Name + ")."); }
                };
                Program.Log("WebView2 " + environment.BrowserVersionString);
                core.Navigate(Policy.AppUrl);
            }
            catch (Exception e) {
                Error("Could not start Microsoft Edge WebView2. Check the Evergreen Runtime and extract all files.\n" +
                    e.GetType().Name);
            }
        }

        private void MessageFromApp(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (IsDisposed || !Policy.IsApp(e.Source) || !Policy.IsApp(app.CoreWebView2.Source)) return;
            string message;
            try { message = e.TryGetWebMessageAsString(); } catch (ArgumentException) { return; }
            if (message == null || message.Length > 160) return;
            var args = message.Split('|');
            int next;
            if (args.Length < 2 || !Policy.Number(args[1],out next) || next < 1) return;
            // Create and dispose child controls outside the WebView event handler.
            BeginInvoke((Action)(() => {
                if (IsDisposed || Disposing || !Policy.IsApp(app.CoreWebView2.Source)) return;
                if (args[0] == "watch" && args.Length == 4)
                {
                    var url = Policy.WatchUrl(args[2],args[3]);
                    if (url != null) OpenWatch(next,args[2],url);
                }
                else if (next == token && args[0] == "box" && args.Length == 8)
                {
                    box = args;
                    PositionWatch();
                }
                else if (next == token && args[0] == "close" && args.Length == 2) CloseWatch();
            }));
        }

        private void PositionWatch()
        {
            if (watch == null || watch.IsDisposed || box == null) return;
            Rectangle bounds = Policy.Stage(box,app.ClientSize);
            bool visible = bounds.Width > 0 && bounds.Height > 0;
            if (visible) watch.Bounds = bounds;
            if (watch.CoreWebView2 != null) watch.CoreWebView2.IsMuted = !visible;
            watch.Visible = visible;
            if (visible) watch.BringToFront();
        }

        private void CloseWatch()
        {
            var old = watch;
            token = 0;
            box = null;
            watch = null;
            if (old != null) { Controls.Remove(old); old.Dispose(); }
        }

        private void Report(WebView2 view, string state)
        {
            if (IsDisposed || watch != view || !Policy.IsApp(app.CoreWebView2.Source)) return;
            app.CoreWebView2.PostWebMessageAsString("state|" + token + "|" + state);
        }

        private async void OpenWatch(int next, string video, string url)
        {
            CloseWatch();
            token = next;
            var pane = watch = NewView();
            try
            {
                pane.Visible = false;
                Controls.Add(pane);
                await pane.EnsureCoreWebView2Async(environment);
                if (pane != watch || IsDisposed) return;
                var core = pane.CoreWebView2;
                Configure(core,false);
                if (core.Profile.IsInPrivateModeEnabled ||
                    core.Profile.ProfileName != app.CoreWebView2.Profile.ProfileName)
                    throw new InvalidOperationException("No shared player profile.");
                core.NewWindowRequested += (_, e) => {
                    if (Policy.AccountRequest(e.Uri)) Report(pane,"signin");
                };
                core.NavigationStarting += (_, e) => {
                    if (Policy.WatchNavigation(e.Uri,video)) return;
                    e.Cancel = true;
                    if (Policy.AccountRequest(e.Uri)) Report(pane,"signin");
                };
                core.NavigationCompleted += (_, e) => {
                    if (watch != pane || e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
                    Report(pane,e.IsSuccess && Policy.WatchNavigation(core.Source,video) ? "ready" : "failed");
                };
                // Single-page watch navigation also changes the source without
                // necessarily starting a new top-level document.
                core.SourceChanged += (_, e) => {
                    if (watch != pane || core.Source == "about:blank" || Policy.WatchNavigation(core.Source,video)) return;
                    BeginInvoke((Action)(() => {
                        if (watch != pane || IsDisposed || Policy.WatchNavigation(core.Source,video)) return;
                        Report(pane,Policy.AccountRequest(core.Source) ? "signin" : "blocked");
                        CloseWatch();
                    }));
                };
                core.ProcessFailed += (_, e) => {
                    if (watch == pane && e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                        Report(pane,"failed");
                };
                PositionWatch();
                core.Navigate(url);
            }
            catch (Exception)
            {
                if (watch != pane || IsDisposed) return;
                Report(pane,"failed");
                CloseWatch();
            }
        }
    }
}
