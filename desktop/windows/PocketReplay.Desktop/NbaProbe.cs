using System;
using System.Diagnostics;
using System.Globalization;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PocketReplay.Desktop
{
    // Opt-in Windows integration test. Only the trusted app receives UI actions.
    // The separate watch control is observed without injecting handlers or pressing Play.
    internal static class NbaProbe
    {
        private const string Dec12 = "bs-jrOS0wls";
        private const string Dec31 = "tVmwC-ORBSs";

        internal static async Task<int> Run(WebView2 app, Func<WebView2> getWatch, Action<string> log)
        {
            var probe = new Probe(app, getWatch);
            int playing = 0, missing = 0, stalled = 0, failures = 0;
            try
            {
                app.CoreWebView2.NewWindowRequested += probe.Popup;
                var init = Stopwatch.StartNew();
                while (await probe.App("return !!(window.PocketDesktop && window.PocketShows && window.PocketStage)") != "true")
                {
                    if (init.ElapsedMilliseconds > 12000) throw new TimeoutException();
                    await Task.Delay(250);
                }
                foreach (string method in new[] { "direct", "embed", "watch", "auto" })
                {
                    bool blocked = method == "auto";
                    string id = blocked ? Dec31 : Dec12;
                    string label = "NBA Nightly 2026-12-" + (blocked ? "31 " : "12 ") + method;
                    try
                    {
                        string result = await probe.Test(method, id, blocked ? 1505 : 1515);
                        probe.CheckWindow();
                        if (result == "PLAYING") playing++;
                        else if (result.StartsWith("MISSING", StringComparison.Ordinal)) missing++;
                        else stalled++;
                        log(label + " " + result);
                    }
                    catch (Exception e)
                    {
                        failures++;
                        log(label + " FAILED SHELL " + probe.Step + " (" + e.GetType().Name + ")");
                    }
                }
                await probe.App("if (window.PocketStage.active) document.getElementById('returnGame').click(); return true");
                probe.CheckWindow();
                if (!probe.SawWatch)
                {
                    failures++;
                    log("FAILED SHELL no in-window YouTube route verified");
                }
            }
            catch (Exception e)
            {
                failures++;
                log("FAILED SHELL initialization or cleanup (" + e.GetType().Name + ")");
            }
            finally
            {
                if (!app.IsDisposed && app.CoreWebView2 != null)
                    app.CoreWebView2.NewWindowRequested -= probe.Popup;
            }
            log("NBA summary PLAYING=" + playing + " MISSING=" + missing + " STALLED=" + stalled + " FAILED SHELL=" + failures);
            // No publisher video is guaranteed on a hosted runner. The summary, not
            // a successful shell exit code, is the evidence for actual playback.
            return failures == 0 ? 0 : 1;
        }

        private sealed class Probe
        {
            private readonly WebView2 app;
            private readonly Func<WebView2> getWatch;
            private readonly Form owner;
            private bool popup;
            public bool SawWatch { get; private set; }
            public string Step { get; private set; }

            public Probe(WebView2 app, Func<WebView2> getWatch)
            {
                this.app = app;
                this.getWatch = getWatch;
                owner = app.FindForm();
            }

            public void Popup(object sender, CoreWebView2NewWindowRequestedEventArgs args)
            {
                args.Handled = true;
                popup = true;
            }

            public void CheckWindow()
            {
                if (popup || owner == null || owner.IsDisposed || app.FindForm() != owner ||
                    Application.OpenForms.Count != 1 || app.CoreWebView2.Source != Policy.AppUrl)
                    throw new InvalidOperationException();
            }

            private static async Task<string> Execute(WebView2 view, string expected, string script)
            {
                if (view.CoreWebView2.Source != expected) throw new InvalidOperationException();
                var read = view.CoreWebView2.ExecuteScriptAsync("(() => { if (location.href !== '" +
                    expected + "') return null; " + script + " })()");
                if (await Task.WhenAny(read, Task.Delay(3000)) != read) throw new TimeoutException();
                if (view.CoreWebView2.Source != expected) throw new InvalidOperationException();
                return await read;
            }

            public Task<string> App(string script)
            {
                CheckWindow();
                return Execute(app, Policy.AppUrl, script);
            }

            // Report numeric media state and a fixed set of visible conditions only.
            // Never copy the page text, URLs, or a visitor's account information.
            private async Task<string> Diagnostic(WebView2 pane, string url, bool direct)
            {
                if (pane == null && !direct)
                    return await App(@"
                        const n = document.getElementById('notice').innerText;
                        return /press play/i.test(n) ? 'needs Play' :
                          /no video data/i.test(n) ? 'no video data reported' :
                          /waiting for video/i.test(n) ? 'no clock progress' :
                          /publisher/i.test(n) ? 'publisher restriction' :
                          /identify/i.test(n) ? 'client identity error' :
                          /buffer/i.test(n) ? 'buffering' : 'no advancing in-app clock';");
                var inspect = @"
                    const v = document.querySelector('SELECTOR') || document.querySelector('#movie_player video');
                    const message = Array.from(document.querySelectorAll(
                      'ytd-player-error-message-renderer,#error-screen,.ytp-error,#movie_player,.ytp-error-content-wrap,yt-playability-error-supported-renderers'))
                      .map(e=>e.innerText||'').join(' ').slice(0,3000);
                    const issue = /confirm.*bot/i.test(message) ? 'verification required' :
                      /sign in/i.test(message) ? 'sign-in prompt' :
                      /unavailable/i.test(message) ? 'unavailable' :
                      /error|went wrong/i.test(message) ? 'player error' :
                      /confirm.*bot/i.test((document.body?.innerText||'').slice(0,500)) ? 'verification required' :
                      document.querySelector('#movie_player button.ytp-play-button[aria-label^=Play]') ?
                      'Play button present' : 'no explicit error';
                    if (!v) return issue + ', no video element';
                    return [issue, v.paused?'paused':'play requested', 'readyState='+v.readyState,
                      'networkState='+v.networkState,'duration='+Math.round(v.duration),
                      'clock='+v.currentTime.toFixed(1),'buffered ranges='+v.buffered.length,
                      'frames='+v.getVideoPlaybackQuality().totalVideoFrames, 'error='+(v.error?.code||0)].join(', ');";
                return direct ? await App(inspect.Replace("SELECTOR","#showVideo")) :
                    await Execute(pane, url, inspect.Replace("SELECTOR","#movie_player video.html5-main-video"));
            }

            public async Task<string> Test(string method, string id, int duration)
            {
                var timer = Stopwatch.StartNew();
                Step = "select playback method";
                if (await App(@"
                    const $ = id => document.getElementById(id);
                    if (window.PocketStage.active) $('returnGame').click();
                    if (!$('queue').open) $('programs').click();
                    else if ($('shows').hidden) $('showsTab').click();
                    document.querySelector('[data-show-kind=nightly]').click();
                    const menu = $('desktopMethod');
                    menu.value = '" + method + @"';
                    menu.dispatchEvent(new Event('change',{bubbles:true}));
                    return menu.value === '" + method + "'") != "true") throw new InvalidOperationException();

                Step = "select exact episode";
                while (true)
                {
                    string found = await App(@"
                        const row = document.querySelector('#show-list button[data-video=" + id + @"][data-full]');
                        if (!row || row.disabled) return false;
                        const group = row.closest('details');
                        if (group) group.open = true;
                        row.click();
                        return true;");
                    if (found == "true") break;
                    if (found != "false") throw new InvalidOperationException();
                    if (timer.ElapsedMilliseconds >= 12000) return "MISSING catalog episode";
                    await Task.Delay(300);
                }

                bool watch = method == "watch" || method == "auto";
                bool direct = method == "direct";
                string url = "https://www.youtube.com/watch?v=" + id;
                string sample = "return v && !v.paused && Math.abs(v.duration - " + duration +
                    ") <= 5 ? Math.round(v.currentTime * 1000) : -1;";
                string appSample = direct ? @"
                    const status = document.querySelector('#show-notice p').dataset.direct;
                    if (status === 'missing') return -2;
                    if (status === 'error') return -3;
                    const v = document.getElementById('showVideo');
                    if (v.hidden || !v.currentSrc) return -4;" + sample : @"
                    const frame = document.querySelector('#tube iframe');
                    if (!frame) return -4;
                    const src = new URL(frame.src);
                    if (src.origin !== 'https://www.youtube.com' || src.pathname !== '/embed/" + id + @"' ||
                        src.searchParams.get('controls') !== '0') return -5;
                    const player = window.PocketStage;
                    const v = {currentTime:player.time, duration:player.duration, paused:player.paused};" + sample;
                Step = watch ? "watch pane" : "in-app player";
                int previous = -1;
                bool routed = false;
                WebView2 observed = null;
                while (timer.ElapsedMilliseconds < 25000)
                {
                    await Task.Delay(700);
                    CheckWindow();
                    var pane = getWatch();
                    string raw;
                    if (watch)
                    {
                        if (pane == null || pane.IsDisposed || !pane.Visible || pane.CoreWebView2 == null ||
                            pane.CoreWebView2.Source != url)
                        {
                            previous = -1;
                            continue;
                        }
                        if (pane == app || pane.FindForm() != owner || pane.Width <= 0 || pane.Height <= 0)
                            throw new InvalidOperationException();
                        if (pane != observed)
                        {
                            observed = pane;
                            observed.CoreWebView2.NewWindowRequested += Popup;
                            previous = -1;
                        }
                        SawWatch = true;
                        raw = await Execute(pane, url, "const v = document.querySelector('#movie_player video.html5-main-video') || document.querySelector('#movie_player video'); " + sample);
                    }
                    else
                    {
                        if (pane != null && !pane.IsDisposed && pane.Visible) throw new InvalidOperationException();
                        raw = await App(appSample);
                    }
                    int now;
                    if (!int.TryParse(raw, NumberStyles.Integer, CultureInfo.InvariantCulture, out now)) now = -1;
                    if (now == -2) return "MISSING direct source";
                    if (now == -3) return "STALLED direct source lookup error";
                    if (now == -5) throw new InvalidOperationException();
                    if (now != -4) routed = true;
                    if (previous >= 0 && now - previous >= 500 && now - previous < 4000) return "PLAYING";
                    previous = now;
                }
                if (!routed && watch) throw new InvalidOperationException();
                return "STALLED " + await Diagnostic(observed, url, direct);
            }
        }
    }
}
