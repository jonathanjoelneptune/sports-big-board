using System;
using System.Web;

namespace PocketReplay.Desktop
{
    // The ordinary YouTube page initiates its own account navigation. The
    // hosted PocketReplay interface cannot supply a sign-in URL or read it.
    internal sealed class WatchRoute
    {
        internal enum Decision { Block, Episode, Account, Confirm, ReturnToEpisode }
        private readonly string video;
        private readonly bool interactive;
        internal bool SigningIn { get; private set; }

        internal WatchRoute(string video, bool interactive)
        {
            this.video = video;
            this.interactive = interactive;
        }

        private static bool Under(string path, string prefix) =>
            path == prefix || path.StartsWith(prefix + "/", StringComparison.Ordinal);

        private static bool Secure(string target, out Uri url) =>
            Uri.TryCreate(target, UriKind.Absolute, out url) && url.Scheme == "https" &&
            url.IsDefaultPort && url.UserInfo.Length == 0;

        private static bool YouTube(string host) =>
            host == "www.youtube.com" || host == "youtube.com" || host == "m.youtube.com";

        private static bool AppAuthorization(Uri url)
        {
            var query = HttpUtility.ParseQueryString(url.Query);
            return query["client_id"] != null || query["redirect_uri"] != null ||
                query["response_type"] != null || query["scope"] != null ||
                url.AbsolutePath.IndexOf("oauth", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        // A normal landing page is only a signal to resume the saved episode.
        // Do not open it or follow any next/continue values from its query string.
        internal bool Landing(string target)
        {
            Uri url;
            if (!interactive || !SigningIn || !Secure(target,out url) || !YouTube(url.Host) ||
                AppAuthorization(url)) return false;
            switch (url.AbsolutePath.TrimEnd('/'))
            {
                case "":
                case "/feed":
                case "/feed/subscriptions":
                case "/feed/you":
                case "/feed/library":
                case "/account":
                    return true;
                default: return false;
            }
        }

        internal static string BlockedNotice(string target)
        {
            Uri url;
            if (Secure(target,out url) && (YouTube(url.Host) || url.Host == "accounts.google.com" ||
                url.Host == "accounts.youtube.com"))
                return "PocketReplay blocked this page. Try Back to video.";
            return "PocketReplay blocked an outside link. Try Back to video.";
        }

        // Keep Google's own account pages (including any rejection screen)
        // visible. PocketReplay does not start OAuth or handle redirects for apps.
        internal static string Origin(string target, bool handoff = false)
        {
            Uri url;
            if (!Secure(target,out url)) return null;
            string path = url.AbsolutePath;
            switch (url.Host)
            {
                case "www.youtube.com":
                    if (!Under(path,"/signin")) return null;
                    break;
                case "accounts.google.com":
                case "accounts.youtube.com":
                    if (handoff && (path == "/accounts/CheckCookie" || path == "/accounts/MergeSession" ||
                        path == "/accounts/CheckConnection")) break;
                    if (!Under(path,"/ServiceLogin") && !Under(path,"/InteractiveLogin") &&
                        !Under(path,"/signin") && !Under(path,"/v2/signin") && !Under(path,"/v3/signin") &&
                        !Under(path,"/AccountChooser") && !Under(path,"/CheckCookie") &&
                        !Under(path,"/deniedsigninrejected") && !Under(path,"/ServiceLoginAuth") &&
                        !Under(path,"/SetSID") && !Under(path,"/accounts/SetSID") &&
                        !Under(path,"/MergeSession") && !Under(path,"/CheckConnection")) return null;
                    break;
                default: return null;
            }
            if (AppAuthorization(url)) return null;
            return "https://" + url.Host;
        }

        internal string AccountOrigin(string target) => Origin(target, SigningIn);
        internal bool Episode(string source) => Policy.WatchNavigation(source,video);

        internal Decision Decide(string source, string target, bool user, bool redirect)
        {
            if (Episode(target)) return Decision.Episode;
            if (Landing(target)) return Decision.ReturnToEpisode;
            if (!interactive || AccountOrigin(target) == null) return Decision.Block;
            if (SigningIn) return Decision.Account;
            // A server redirect on initial playback is not a click on Sign in.
            if (redirect || !Episode(source)) return Decision.Block;
            return user ? Decision.Account : Decision.Confirm;
        }

        internal void Begin() { SigningIn = true; }
        internal void End() { SigningIn = false; }

        internal bool Popup(string source, string target, bool user) =>
            interactive && user && (Episode(source) || (SigningIn && AccountOrigin(source) != null)) &&
            (AccountOrigin(target) != null || Landing(target));

        internal static void Test()
        {
            const string id = "bs-jrOS0wls";
            var watch = Policy.WatchUrl(id,"0");
            const string link = "https://www.youtube.com/signin?next=watch";
            const string google = "https://accounts.google.com/ServiceLogin?service=youtube";
            const string login = "https://accounts.google.com/v3/signin/identifier?service=youtube";
            const string cookie = "https://accounts.youtube.com/accounts/CheckCookie";
            const string home = "https://www.youtube.com/?app=desktop";
            var route = new WatchRoute(id,true);
            if (route.Decide(watch,link,true,false) != Decision.Account ||
                route.Decide(watch,google,false,false) != Decision.Confirm ||
                route.Decide(watch,google,true,true) != Decision.Block ||
                route.Decide(Policy.AppUrl,google,true,false) != Decision.Block ||
                !route.Popup(watch,google,true) || route.Popup(watch,google,false) ||
                route.Popup("https://example.org",google,true) ||
                route.Decide(watch,home,true,false) != Decision.Block ||
                route.Decide(watch,cookie,true,false) != Decision.Block ||
                new WatchRoute(id,false).Decide(watch,link,true,false) != Decision.Block)
                throw new InvalidOperationException("Unexpected account entry.");
            route.Begin();
            if (route.Decide(link,google,false,true) != Decision.Account ||
                route.Decide(google,login,false,true) != Decision.Account ||
                route.Decide(login,"https://accounts.google.com/v3/signin/rejected",false,false) != Decision.Account ||
                route.Decide(login,"https://accounts.youtube.com/accounts/SetSID",false,true) != Decision.Account ||
                route.Decide(login,cookie,false,true) != Decision.Account ||
                route.Decide(cookie,home,false,true) != Decision.ReturnToEpisode ||
                route.Decide(cookie,"https://m.youtube.com/feed/you",false,true) != Decision.ReturnToEpisode ||
                !route.Popup(cookie,home,true) || route.Popup(cookie,home,false) ||
                route.Decide(login,watch,false,true) != Decision.Episode)
                throw new InvalidOperationException("Unexpected account redirect.");
            foreach (string blocked in new[] { "http://accounts.google.com/signin",
                "https://accounts.google.com.example/signin", "https://user@accounts.google.com/signin",
                "https://accounts.google.com:444/signin", "https://accounts.google.com/o/oauth2/v2/auth",
                login + "&client_id=test", "https://www.youtube.com/redirect", "https://example.org/signin",
                "https://www.youtube.com.example/", "https://youtube.com:444/",
                "https://name@www.youtube.com/", home + "&redirect_uri=test", cookie + "?client_id=test",
                Policy.WatchUrl("tVmwC-ORBSs","0"), "file:///signin" })
                if (route.Decide(login,blocked,true,false) != Decision.Block || route.Popup(login,blocked,true))
                    throw new InvalidOperationException("Unexpected account destination.");
            route.End();
            if (route.Landing(home) || route.AccountOrigin(cookie) != null ||
                route.Decide(login,google,false,true) != Decision.Block)
                throw new InvalidOperationException("Account mode persisted after return.");
        }
    }
}
