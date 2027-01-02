using System;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PocketReplay.Desktop
{
    // Run once with --profile-write and again with --profile-read. This tests
    // browser-managed site storage, never a person's account or watch history.
    internal static class ProfileProbe
    {
        private const string Page = "https://fixture.example.invalid/";
        private const string Matches =
            "localStorage.getItem('probe') === 'saved' && localStorage.getItem('playback') === 'watch'";

        internal static int Run(bool write)
        {
            var operation = write ? "WRITE" : "READ";
            var log = Path.Combine(Program.Home, "Profile-test.txt");
            var failure = "closed early";
            try
            {
                Directory.CreateDirectory(Program.Home);
                using (var form = new Form { Text = "PocketReplay profile check", Width = 640, Height = 360 })
                using (var timer = new Timer { Interval = 35000 })
                {
                    timer.Tick += delegate { failure = "timeout"; form.Close(); };
                    form.Shown += async delegate
                    {
                        timer.Start();
                        try { failure = await Check(form, write); }
                        catch (Exception e) { failure = e.GetType().Name; }
                        if (!form.IsDisposed) form.Close();
                    };
                    Application.Run(form);
                }
            }
            catch (Exception e) { failure = e.GetType().Name; }
            string result = failure == null
                ? "PASS " + operation + " persistent profile and shared playback preference"
                : "FAIL " + operation + " " + failure;
            try
            {
                if (write) File.WriteAllText(log, result + Environment.NewLine);
                else File.AppendAllText(log, result + Environment.NewLine);
            }
            catch (Exception) { return 1; }
            return failure == null ? 0 : 1;
        }

        private static async Task<string> Check(Form form, bool write)
        {
            var environment = await CoreWebView2Environment.CreateAsync(null,
                Path.Combine(Program.Home, "ProfileProbe"));
            var exited = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            environment.BrowserProcessExited += (_, e) =>
                exited.TrySetResult(e.BrowserProcessExitKind == CoreWebView2BrowserProcessExitKind.Normal);
            using (var first = new WebView2 { Dock = DockStyle.Top, Height = 140 })
            using (var second = new WebView2 { Dock = DockStyle.Bottom, Height = 140 })
            {
                form.Controls.Add(first);
                form.Controls.Add(second);
                var a = await Fixture(first, environment);
                if (write)
                    await a.ExecuteScriptAsync("localStorage.setItem('probe','saved'); localStorage.setItem('playback','watch');");
                if (await a.ExecuteScriptAsync(Matches) != "true")
                    return write ? "write mismatch" : "restart mismatch";

                var b = await Fixture(second, environment);
                if (a.Profile.ProfileName != b.Profile.ProfileName || await b.ExecuteScriptAsync(Matches) != "true")
                    return "second control mismatch";
                // Consume the marker so a subsequent read cannot pass on an old run.
                if (!write)
                    await b.ExecuteScriptAsync("localStorage.removeItem('probe'); localStorage.removeItem('playback');");
            }
            // Wait for the browser to release the profile before starting the next process.
            var normal = await exited.Task;
            GC.KeepAlive(environment);
            return normal ? null : "browser shutdown";
        }

        private static async Task<CoreWebView2> Fixture(WebView2 view, CoreWebView2Environment environment)
        {
            await view.EnsureCoreWebView2Async(environment);
            var core = view.CoreWebView2;
            if (core.Profile.IsInPrivateModeEnabled) throw new InvalidOperationException();
            var loaded = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            core.Settings.IsWebMessageEnabled = false;
            core.Settings.AreHostObjectsAllowed = false;
            core.NavigationStarting += (_, e) => e.Cancel = e.Uri != Page;
            core.NewWindowRequested += (_, e) => e.Handled = true;
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
                CoreWebView2WebResourceRequestSourceKinds.All);
            core.WebResourceRequested += (_, e) =>
            {
                bool page = e.Request.Uri == Page && e.ResourceContext == CoreWebView2WebResourceContext.Document;
                string html = page ? "<!doctype html><title>Profile check</title><p>Local playback preference check</p>" : "";
                e.Response = environment.CreateWebResourceResponse(new MemoryStream(Encoding.UTF8.GetBytes(html)),
                    page ? 200 : 404, page ? "OK" : "Not Found",
                    "Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nContent-Security-Policy: default-src 'none'");
            };
            core.NavigationCompleted += (_, e) =>
                loaded.TrySetResult(e.IsSuccess && e.HttpStatusCode == 200 && core.Source == Page);
            core.Navigate(Page);
            if (!await loaded.Task) throw new InvalidDataException();
            return core;
        }
    }
}
