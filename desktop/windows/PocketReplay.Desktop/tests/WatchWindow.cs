using System;
using System.Diagnostics;
using System.IO;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace PocketReplay.Desktop
{
    // One release check on an empty Windows runner. Interact only with the
    // YouTube watch page and native controls. No script runs on Google pages.
    internal sealed partial class PlayerForm
    {
        private static readonly string Temp = Environment.GetEnvironmentVariable("RUNNER_TEMP");
        private static void Note(string status) =>
            File.AppendAllText(Path.Combine(Temp,"Watch-test.txt"),status + Environment.NewLine);

        [STAThread]
        public static int Main()
        {
            if (Environment.GetEnvironmentVariable("GITHUB_ACTIONS") != "true" || string.IsNullOrEmpty(Temp))
                return 1;
            Environment.SetEnvironmentVariable("WEBVIEW2_USER_DATA_FOLDER",
                Path.Combine(Temp, "Guest-" + Guid.NewGuid().ToString("N")));
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            var result = 1;
            using (var owner = new PlayerForm("free"))
            {
                owner.Shown += async delegate {
                    try { await owner.CheckWatchWindow(); result = 0; }
                    catch (Exception e) { Note("Failed window check " + e.GetType().Name); }
                    finally { if (!owner.IsDisposed) owner.Close(); }
                };
                Application.Run(owner);
            }
            return result;
        }

        private static async Task WaitUntil(Func<bool> ready)
        {
            var timer = Stopwatch.StartNew();
            while (!ready())
            {
                if (timer.ElapsedMilliseconds > 20000) throw new TimeoutException();
                await Task.Delay(200);
            }
        }

        private async Task CheckWatchWindow()
        {
            const string video = "bs-jrOS0wls";
            await WaitUntil(() => app.CoreWebView2 != null && !banner.Visible);
            OpenWatch(1,video,Policy.WatchUrl(video,"0"));
            box = "box|1|0|0|1024|500|1024|640".Split('|');
            PositionWatch();
            await WaitUntil(() => watch?.CoreWebView2 != null && Policy.WatchNavigation(watch.Source?.AbsoluteUri,video));
            var original = watch;
            var core = original.CoreWebView2;
            if (core.Settings.IsWebMessageEnabled || core.Settings.AreHostObjectsAllowed || core.Settings.IsPasswordAutosaveEnabled)
                throw new InvalidOperationException();
            Note("PASS isolated YouTube view");
            var timer = Stopwatch.StartNew();
            bool clicked = false;
            while (timer.ElapsedMilliseconds < 18000 && !accountBar.Visible &&
                Policy.WatchNavigation(core.Source, video))
            {
                await Task.Delay(450);
                if (!Policy.WatchNavigation(core.Source, video) || accountBar.Visible) break;
                var attempt = await core.ExecuteScriptAsync(@"
                    (() => {
                      if(location.origin!=='https://www.youtube.com'||location.pathname!=='/watch')return false;
                      const link = Array.from(document.links).find(a=>a.offsetWidth>0 &&
                        /^https:\/\/(accounts\.google\.com\/(ServiceLogin|v3\/signin\/)|www\.youtube\.com\/signin)([?\/]|$)/.test(a.href));
                      if(!link)return false;
                      link.click();
                      return true;
                    })()");
                if (attempt == "true" || attempt == "null") { clicked = true; break; }
            }
            if (!clicked && !accountBar.Visible)
            {
                Note("INCONCLUSIVE YouTube did not expose a public sign-in link.");
                return;
            }
            Note("Followed the public link on YouTube");
            timer.Restart();
            bool continued = false, reached = false;
            while (timer.ElapsedMilliseconds < 15000)
            {
                if (original != watch || original.IsDisposed) throw new InvalidOperationException();
                if (accountBar.Visible && continueSignIn.Visible && !continued)
                {
                    continued = true;
                    continueSignIn.PerformClick();
                }
                if (WatchRoute.Origin(core.Source) == "https://accounts.google.com")
                {
                    reached = true;
                    await Task.Delay(1500);
                    break;
                }
                await Task.Delay(200);
            }
            if (!accountBar.Visible || Application.OpenForms.Count != 1)
                throw new InvalidOperationException();
            if (reached)
            {
                var path = new Uri(core.Source).AbsolutePath;
                Note(path.IndexOf("rejected",StringComparison.OrdinalIgnoreCase) >= 0 ?
                    "GOOGLE returned a rejection route before credential entry." :
                    "PASS reached Google in the same window. No account submitted.");
            }
            else Note("INCONCLUSIVE no Google destination confirmed.");
            backToVideo.PerformClick();
            await WaitUntil(() => watch != null && watch != original && watch.Visible &&
                watch.CoreWebView2 != null && Policy.WatchNavigation(watch.CoreWebView2.Source,video));
            if (accountBar.Visible || !app.Enabled || watch.Width < 200 || watch.Height < 100 ||
                Application.OpenForms.Count != 1) throw new InvalidOperationException();
            Note("PASS back to the original episode in the same window");
        }
    }
}
