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
    internal sealed partial class PlayerForm : Form
    {
        private readonly WebView2 app = NewView();
        private WebView2 watch;
        private readonly Panel accountBar = new Panel { Visible = false, BackColor = Color.FromArgb(30,33,37) };
        private readonly Label accountOrigin = new Label {
            Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft, ForeColor = Color.WhiteSmoke,
            AutoEllipsis = true, Padding = new Padding(10,0,0,0)
        };
        private readonly Button backToVideo = AccountButton("Back to video");
        private readonly Button continueSignIn = AccountButton("Continue");
        private Action returnEpisode, confirmAccount;

        private static Button AccountButton(string text) => new Button {
            Text = text, Dock = DockStyle.Right, AutoSize = true, FlatStyle = FlatStyle.Flat,
            ForeColor = Color.WhiteSmoke, Padding = new Padding(8,0,8,0), UseVisualStyleBackColor = false
        };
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
            accountBar.Controls.Add(accountOrigin);
            accountBar.Controls.Add(continueSignIn);
            accountBar.Controls.Add(backToVideo);
            Controls.Add(accountBar);
            backToVideo.Click += delegate { returnEpisode?.Invoke(); };
            continueSignIn.Click += delegate { confirmAccount?.Invoke(); };
            banner.BringToFront();
            InstallCaption();
            Shown += async delegate {
                int dark = 1;
                DwmSetWindowAttribute(Handle,20,ref dark,sizeof(int));
                PlaceWindow(side);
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
            FormClosing += delegate { closing.Cancel(); StopDesktop(); CloseWatch(); };
        }

        private static void Configure(CoreWebView2 core, bool trusted)
        {
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsWebMessageEnabled = trusted;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsZoomControlEnabled = false;
            core.Settings.IsPinchZoomEnabled = false;
            core.Settings.AreBrowserAcceleratorKeysEnabled = false;
            if (trusted) core.NewWindowRequested += (_, e) => e.Handled = true;
            else
            {
                core.Settings.IsPasswordAutosaveEnabled = false;
                core.Settings.IsGeneralAutofillEnabled = false;
                core.Settings.AreDevToolsEnabled = false;
            }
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
            shortcutsRequested = false;
            SetShortcuts(false);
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
                    shortcutsRequested = false;
                    SetShortcuts(false);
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
                        HideCaption();
                        banner.Visible = false;
                        if (ActiveForm == this) app.Focus();
                        Program.Result = 0;
                        if (Program.Probe && !probing)
                        {
                            probing = true;
                            VerifyCaption();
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
            if (IsDisposed || accountBar.Visible || !Policy.IsApp(e.Source) || !Policy.IsApp(app.CoreWebView2.Source)) return;
            string message;
            try { message = e.TryGetWebMessageAsString(); } catch (ArgumentException) { return; }
            if (message == null || message.Length > 160) return;
            var args = message.Split('|');
            int next;
            if (args.Length < 2 || !Policy.Number(args[1],out next) || next < 1) return;
            // Create and dispose child controls outside the WebView event handler.
            BeginInvoke((Action)(() => {
                if (IsDisposed || Disposing || accountBar.Visible || !Policy.IsApp(app.CoreWebView2.Source)) return;
                if (Policy.DesktopOptions(args)) ApplyDesktop(args);
                else if (Policy.Caption(args)) RevealCaption(args[2] == "touch");
                else if (args[0] == "watch" && args.Length == 4)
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

        // This strip is a Windows control above the unprivileged browser. Never
        // display the account path, query string, or a title supplied by a page.
        private void ShowAccount(string label, Action confirm = null)
        {
            HideCaption();
            accountOrigin.Text = label;
            confirmAccount = confirm;
            continueSignIn.Visible = confirm != null;
            accountBar.Visible = true;
            app.Enabled = false;
            PositionWatch();
        }

        private void HideAccount()
        {
            confirmAccount = null;
            accountBar.Visible = false;
            app.Enabled = true;
            PositionWatch();
        }

        private void PositionWatch()
        {
            if (watch == null || watch.IsDisposed) return;
            if (accountBar.Visible)
            {
                var height = Math.Max(44 * DeviceDpi / 96, backToVideo.PreferredSize.Height + 8);
                accountBar.SetBounds(0,0,ClientSize.Width,height);
                watch.SetBounds(0,height,ClientSize.Width,Math.Max(1,ClientSize.Height-height));
                watch.Visible = true;
                watch.BringToFront();
                accountBar.BringToFront();
                return;
            }
            if (box == null) return;
            Rectangle bounds = Policy.Stage(box,app.ClientSize);
            bool visible = bounds.Width > 0 && bounds.Height > 0;
            if (visible) watch.Bounds = bounds;
            if (watch.CoreWebView2 != null) watch.CoreWebView2.IsMuted = !visible;
            watch.Visible = visible;
            if (visible)
            {
                watch.BringToFront();
                if (windowActions.Visible) { moveGrip.BringToFront(); windowActions.BringToFront(); }
            }
        }

        private void CloseWatch()
        {
            var old = watch;
            token = 0;
            box = null;
            watch = null;
            returnEpisode = null;
            HideAccount();
            if (old != null)
            {
                Controls.Remove(old);
                old.Dispose();
                if (shortcutsRequested && !closing.IsCancellationRequested) RefreshDesktopStatus();
            }
        }

        private void Report(WebView2 view, string state)
        {
            if (IsDisposed || watch != view || !Policy.IsApp(app.CoreWebView2.Source)) return;
            app.CoreWebView2.PostWebMessageAsString("state|" + token + "|" + state);
        }

        private async void OpenWatch(int next, string video, string url)
        {
            // Back to video keeps the same JS owner. It will not send a second
            // rectangle until the layout changes, so retain this owner's bounds.
            var previousBox = token == next ? box : null;
            CloseWatch();
            box = previousBox;
            token = next;
            var pane = watch = NewView();
            SetShortcuts(false);
            try
            {
                pane.Visible = false;
                pane.KeyDown += CaptionKey;
                Controls.Add(pane);
                await pane.EnsureCoreWebView2Async(environment);
                if (pane != watch || IsDisposed) return;
                var core = pane.CoreWebView2;
                Configure(core,false);
                if (core.Profile.IsInPrivateModeEnabled ||
                    core.Profile.ProfileName != app.CoreWebView2.Profile.ProfileName)
                    throw new InvalidOperationException("No shared player profile.");
                var route = new WatchRoute(video, !Program.Probe);
                bool Current() => !IsDisposed && !Disposing && watch == pane && !pane.IsDisposed;
                void Back()
                {
                    if (Current()) OpenWatch(next,video,url);
                }
                returnEpisode = Back;

                // A sign-in can land on YouTube's home page instead of /watch.
                // Reuse Back's original video, timestamp, profile and rectangle.
                // WebView2 callbacks must unwind before we dispose the old pane.
                bool returning = false;
                void ResumeEpisode()
                {
                    if (returning || !Current() || !route.SigningIn) return;
                    returning = true;
                    ShowAccount("Returning to video…");
                    BeginInvoke((Action)Back);
                }

                // Only replay an unchanged link from the watch control, never a
                // URI supplied by the hosted app. No scripts run on account pages.
                void Follow(string target)
                {
                    if (!Current() || returning || route.AccountOrigin(target) == null) return;
                    route.Begin();
                    ShowAccount("Opening YouTube sign-in…");
                    core.Navigate(target);
                }
                core.NewWindowRequested += (_, e) => {
                    e.Handled = true;
                    if (!Current() || !e.IsUserInitiated) return;
                    var target = e.Uri;
                    if (!route.Popup(e.OriginalSourceFrameInfo?.Source,target,true)) return;
                    if (route.Landing(target)) { ResumeEpisode(); return; }
                    BeginInvoke((Action)(() => Follow(target)));
                };
                core.NavigationStarting += (_, e) => {
                    if (!Current() || returning) { e.Cancel = true; return; }
                    var action = route.Decide(core.Source,e.Uri,e.IsUserInitiated,e.IsRedirected);
                    if (action == WatchRoute.Decision.Episode) return;
                    if (action == WatchRoute.Decision.Account)
                    {
                        if (!route.SigningIn)
                        {
                            route.Begin();
                            ShowAccount("Opening YouTube sign-in…");
                        }
                        return;
                    }
                    e.Cancel = true;
                    if (action == WatchRoute.Decision.ReturnToEpisode) { ResumeEpisode(); return; }
                    if (action == WatchRoute.Decision.Confirm)
                    {
                        // WebView2 may classify a link handled by YouTube's own
                        // JavaScript as programmatic. Require a native click.
                        var target = e.Uri;
                        ShowAccount("Continue to YouTube sign-in?", () => Follow(target));
                    }
                    else if (route.SigningIn)
                        ShowAccount(WatchRoute.BlockedNotice(e.Uri));
                };
                core.NavigationCompleted += (_, e) => {
                    if (!Current() || returning || e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
                    if (route.SigningIn)
                    {
                        // Leave any Google refusal visible. Loading an account
                        // page or returning to a video is not proof of login.
                        var origin = route.AccountOrigin(core.Source);
                        if (origin != null) ShowAccount(origin);
                        else if (!e.IsSuccess) ShowAccount("The sign-in page could not load.");
                        return;
                    }
                    Report(pane,e.IsSuccess && route.Episode(core.Source) ? "ready" : "failed");
                };
                core.SourceChanged += (_, e) => {
                    if (!Current() || returning || core.Source == "about:blank") return;
                    if (route.Landing(core.Source)) { ResumeEpisode(); return; }
                    if (route.Episode(core.Source))
                    {
                        if (route.SigningIn || accountBar.Visible)
                        {
                            route.End();
                            HideAccount();
                            Report(pane,"ready");
                        }
                        return;
                    }
                    var origin = route.AccountOrigin(core.Source);
                    if (origin != null && route.SigningIn)
                    {
                        ShowAccount(origin);
                        return;
                    }
                    // YouTube can also change to /signin using history.pushState.
                    if (!Program.Probe && origin == "https://www.youtube.com")
                    {
                        var target = core.Source;
                        ShowAccount("Continue to YouTube sign-in?", () => Follow(target));
                        return;
                    }
                    // Same-document changes can occur without NavigationStarting.
                    BeginInvoke((Action)(() => {
                        if (!Current() || returning || route.Episode(core.Source)) return;
                        if (route.SigningIn)
                        {
                            if (route.AccountOrigin(core.Source) == null)
                                ShowAccount(WatchRoute.BlockedNotice(core.Source));
                            return;
                        }
                        Report(pane,"blocked");
                        CloseWatch();
                    }));
                };
                core.ProcessFailed += (_, e) => {
                    if (!Current() || e.ProcessFailedKind != CoreWebView2ProcessFailedKind.RenderProcessExited) return;
                    if (accountBar.Visible) ShowAccount("The sign-in page stopped responding.");
                    else Report(pane,"failed");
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
