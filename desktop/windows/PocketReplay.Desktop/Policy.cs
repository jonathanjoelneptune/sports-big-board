using System;
using System.Drawing;
using System.Globalization;
using System.Text.RegularExpressions;

namespace PocketReplay.Desktop
{
    internal static class Policy
    {
        internal static readonly string AppUrl =
            "https://jonathanjoelneptune.github.io/sports-big-board/ui/pocketreplay/?desktop=" + UpdateStartup.Version;

        internal static bool IsApp(string url) => String.Equals(url, AppUrl, StringComparison.Ordinal);

        internal static bool MediaOrigin(string source)
        {
            Uri origin;
            return Uri.TryCreate(source, UriKind.Absolute, out origin) &&
                origin.Scheme == "https" && origin.IsDefaultPort && origin.UserInfo.Length == 0 &&
                (origin.Host == "www.youtube.com" || origin.Host == "www.youtube-nocookie.com" ||
                 origin.Host == new Uri(AppUrl).Host);
        }

        // Desktop preferences select predefined behaviors. The hosted player
        // cannot supply key codes, window coordinates or process settings.
        internal static bool DesktopOptions(string[] args) =>
            args.Length == 6 && args[0] == "configure" && args[1] == "1" &&
            Flag(args[2]) && Flag(args[3]) && UpdateStartup.Side(args[4]) == args[4] && Flag(args[5]);

        // Web content may only ask to show controls. Actual window operations
        // require a native click or local keyboard interaction.
        internal static bool Caption(string[] args) =>
            args.Length == 3 && args[0] == "caption" && args[1] == "1" &&
            (args[2] == "touch" || args[2] == "mouse");

        private static bool Flag(string value) => value == "0" || value == "1";

        internal static bool Number(string value, out int n) =>
            int.TryParse(value, NumberStyles.None, CultureInfo.InvariantCulture, out n) && n >= 0;

        internal static string WatchUrl(string video, string seconds)
        {
            int at;
            if (video == null || !Regex.IsMatch(video, @"\A[a-zA-Z0-9_-]{11}\z") ||
                !Number(seconds, out at) || at > 86400) return null;
            return "https://www.youtube.com/watch?v=" + video + (at == 0 ? "" : "&t=" + at.ToString(CultureInfo.InvariantCulture) + "s");
        }

        internal static bool WatchNavigation(string target, string video)
        {
            Uri url;
            if (!Uri.TryCreate(target, UriKind.Absolute, out url) || url.Scheme != "https" ||
                url.Host != "www.youtube.com" || !url.IsDefaultPort || url.UserInfo.Length > 0 ||
                url.AbsolutePath != "/watch") return false;
            var values = System.Web.HttpUtility.ParseQueryString(url.Query);
            return values["v"] == video && !string.IsNullOrEmpty(video);
        }

        // CSS pixels are relative to the content area. Scale each edge using
        // the WinForms client size even when the window spans different DPIs.
        internal static Rectangle Stage(string[] message, Size client)
        {
            if (message.Length != 8 || client.Width < 1 || client.Height < 1) return Rectangle.Empty;
            var a = new int[6];
            for (int i = 0; i < a.Length; ++i)
                if (!Number(message[i+2], out a[i]) || a[i] > 32768) return Rectangle.Empty;
            int x = a[0], y = a[1], w = a[2], h = a[3], vw = a[4], vh = a[5];
            if (w < 1 || h < 1 || vw == 0 || vh == 0 || x >= vw || y >= vh) return Rectangle.Empty;
            double dx = (double)client.Width/vw, dy = (double)client.Height/vh;
            return Rectangle.FromLTRB((int)Math.Round(x*dx), (int)Math.Round(y*dy),
                (int)Math.Round(Math.Min(x+w,vw)*dx), (int)Math.Round(Math.Min(y+h,vh)*dy));
        }

        internal static void Test()
        {
            string id = "tVmwC-ORBSs";
            var url = WatchUrl(id, "153");
            if (url != "https://www.youtube.com/watch?v=tVmwC-ORBSs&t=153s" ||
                !WatchNavigation(url,id) || WatchNavigation(url + "&v=bs-jrOS0wls",id) ||
                WatchNavigation(url.Replace(".com/", ".com.example/"),id) ||
                WatchNavigation(url,"bs-jrOS0wls") || WatchUrl(id,"-1") != null ||
                WatchUrl("file:///bad","0") != null || WatchUrl(id,"86401") != null ||
                IsApp(AppUrl+"x") || IsApp(AppUrl.Replace("https:", "http:")) ||
                WatchNavigation("https://accounts.google.com/",id) ||
                !MediaOrigin(AppUrl) || !MediaOrigin(url) || MediaOrigin("http://www.youtube.com") ||
                MediaOrigin("https://www.youtube.com.example/") || MediaOrigin("https://www.youtube.com:94/"))
                throw new InvalidOperationException("Player origin or video validation failed.");
            if (!DesktopOptions("configure|1|1|0|full|1".Split('|')) ||
                !DesktopOptions("configure|1|0|1|auto|0".Split('|')) ||
                DesktopOptions("configure|1|1|0|bad|1".Split('|')) ||
                DesktopOptions("configure|1|1|yes|left|1".Split('|')) ||
                DesktopOptions("configure|1|0|1|free|1|extra".Split('|')) ||
                DesktopOptions("configure|2|1|1|right|1".Split('|')))
                throw new InvalidOperationException("Desktop options validation failed.");
            if (!Caption("caption|1|mouse".Split('|')) || !Caption("caption|1|touch".Split('|')) ||
                Caption("caption|2|mouse".Split('|')) || Caption("caption|1|close".Split('|')) ||
                Caption("caption|1|mouse|extra".Split('|')))
                throw new InvalidOperationException("Invalid caption command policy.");
            WatchRoute.Test();
            var size = new Size(1280,720);
            if (Stage("box|1|0|72|1024|400|1024|576".Split('|'),size) != new Rectangle(0,90,1280,500) ||
                !Stage("box|1|0|0|0|0|1024|576".Split('|'),size).IsEmpty ||
                !Stage("box|1|0|0|300|300|0|0".Split('|'),size).IsEmpty)
                throw new InvalidOperationException("Unexpected physical player bounds.");
        }
    }
}
