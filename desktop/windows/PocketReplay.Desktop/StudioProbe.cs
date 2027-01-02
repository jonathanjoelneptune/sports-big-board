using System;
using System.Diagnostics;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PocketReplay.Desktop
{
    // Opt-in Windows smoke test. The only network activity comes from using
    // PocketReplay itself. Keep publisher URLs and page text out of the log.
    internal static class StudioProbe
    {
        internal static async Task<int> Run(WebView2 app, Func<WebView2> getWatch, Action<string> log)
        {
            var owner = app.FindForm();
            var popup = false;
            void OnPopup(object sender, CoreWebView2NewWindowRequestedEventArgs args)
            {
                popup = true;
                args.Handled = true;
            }

            void CheckWindow()
            {
                if (popup || owner == null || owner.IsDisposed || app.FindForm() != owner ||
                    Application.OpenForms.Count != 1 || !Policy.IsApp(app.CoreWebView2.Source) ||
                    getWatch() != null) throw new InvalidOperationException();
            }

            async Task<string> App(string script, bool requireDirect = false)
            {
                CheckWindow();
                var read = app.CoreWebView2.ExecuteScriptAsync("(() => { if (location.href !== '" +
                    Policy.AppUrl + "') return null; " +
                    (requireDirect ? "if (document.querySelector('#tube iframe')) return null; " : "") +
                    script + " })()");
                if (await Task.WhenAny(read, Task.Delay(3000)) != read) throw new TimeoutException();
                CheckWindow();
                var value = await read;
                if (string.IsNullOrEmpty(value) || value == "null") throw new InvalidOperationException();
                return value;
            }

            var step = "menu";
            try
            {
                app.CoreWebView2.NewWindowRequested += OnPopup;
                if (await App(@"
                    const byId = id => document.getElementById(id);
                    if (!window.PocketDesktop || !window.PocketShows) return false;
                    if (!byId('queue').open) byId('programs').click();
                    else if (byId('shows').hidden) byId('showsTab').click();
                    const tab = document.querySelector('[data-show-kind=espn]');
                    tab.click();
                    return byId('queue').open && tab.getAttribute('aria-pressed') === 'true';") != "true")
                    throw new InvalidOperationException();

                step = "listing";
                var timer = Stopwatch.StartNew();
                string id = null, series = null;
                while (timer.ElapsedMilliseconds < 25000)
                {
                    var raw = await App(@"
                        const row = document.querySelector('#show-list button[data-espn]');
                        if (!row || row.disabled) return false;
                        const id = row.dataset.espn, series = row.dataset.series || '';
                        if (!/^[0-9]{1,16}$/.test(id)) return null;
                        const safe = /^[A-Za-z0-9][A-Za-z0-9 .!():+_-]{0,60}$/.test(series) ? series : 'ESPN';
                        row.click();
                        return id + '|' + safe;");
                    if (raw == "false") { await Task.Delay(400); continue; }
                    var choice = Regex.Match(raw, "\\A\\\"([0-9]{1,16})\\|([A-Za-z0-9][A-Za-z0-9 .!():+_-]{0,60})\\\"\\z");
                    if (!choice.Success) throw new InvalidOperationException();
                    id = choice.Groups[1].Value;
                    series = choice.Groups[2].Value;
                    break;
                }
                if (id == null)
                {
                    log("ESPN NOT CONFIRMED | no available studio listing");
                    return 0;
                }

                step = "direct playback";
                var label = "ESPN " + id + " | " + series;
                timer.Restart();
                int start = -1, initialFrames = 0, duration = 0, time = 0, frames = 0;
                while (timer.ElapsedMilliseconds < 30000)
                {
                    await Task.Delay(500);
                    var raw = await App(@"
                        const video = document.getElementById('showVideo');
                        if (!document.querySelector('#desk > video').paused ||
                            document.getElementById('queue').open) return null;
                        if (video.hidden || !video.getAttribute('src')) return false;
                        const source = new URL(video.currentSrc || video.src);
                        if (video.dataset.espn !== '" + id + @"' ||
                            source.origin !== 'https://espnmedia-cdn.akamaized.net' ||
                            source.username || source.password ||
                            !/^\/espn\/media\/.+\.mp4$/i.test(source.pathname)) return null;
                        if (video.error || video.paused || video.seeking || video.ended ||
                            !Number.isFinite(video.duration) || video.duration <= 0 ||
                            video.readyState < 2 || !video.currentSrc) return false;
                        return [Math.round(video.duration*1000),Math.round(video.currentTime*1000),
                                video.getVideoPlaybackQuality().totalVideoFrames].join('|');", true);
                    if (raw == "false") { start = -1; continue; }
                    var values = Regex.Match(raw, "\\A\\\"([0-9]+)\\|([0-9]+)\\|([0-9]+)\\\"\\z");
                    if (!values.Success) throw new InvalidOperationException();
                    int length = int.Parse(values.Groups[1].Value);
                    time = int.Parse(values.Groups[2].Value);
                    frames = int.Parse(values.Groups[3].Value);
                    if (start < 0 || duration != length || time < start)
                    {
                        start = time;
                        duration = length;
                        initialFrames = frames;
                    }
                    if (time - start >= 2000 && frames > initialFrames && time <= duration)
                    {
                        log(label + " PLAYING | durationMs=" + duration + " advancedMs=" +
                            (time - start) + " frames=" + frames);
                        return 0;
                    }
                }
                log(label + " NOT CONFIRMED | durationMs=" + duration + " clockMs=" + time + " frames=" + frames);
                return 0;
            }
            catch (Exception)
            {
                log("ESPN NOT CONFIRMED | FAILED SHELL " + step);
                return 1;
            }
            finally
            {
                if (!app.IsDisposed && app.CoreWebView2 != null)
                    app.CoreWebView2.NewWindowRequested -= OnPopup;
            }
        }
    }
}
