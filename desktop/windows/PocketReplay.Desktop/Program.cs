using System;
using System.IO;
using System.Windows.Forms;

namespace PocketReplay.Desktop
{
    internal static class Program
    {
        internal static readonly string Home = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PocketReplay", "Desktop-0.7");
        internal static bool Probe;
        internal static bool Studio;
        private static string Report => Path.Combine(Home, Studio ? "Studio-test.txt" : "NBA-test.txt");
        internal static int Result = 1;
        internal static void Log(string message)
        {
            if (!Probe) return;
            File.AppendAllText(Report, message + Environment.NewLine);
        }

        [STAThread]
        private static int Main(string[] args)
        {
            Studio = Array.IndexOf(args, "--test-studio") >= 0;
            Probe = Studio || Array.IndexOf(args, "--test-nba") >= 0;
            var profile = args.Length == 1 && (args[0] == "--profile-write" || args[0] == "--profile-read");
            var selfTest = Array.IndexOf(args, "--self-test") >= 0;
            try
            {
                if (selfTest || Probe)
                {
                    Placement.Test();
                    Policy.Test();
                    PlayerForm.TestDesktopShortcuts();
                    PlayerForm.TestCaption();
                    if (selfTest) return 0;
                }
                Directory.CreateDirectory(Home);
                if (Probe)
                {
                    File.WriteAllText(Report,
                        "PocketReplay Desktop " + UpdateStartup.Version + " | " + DateTime.UtcNow.ToString("u") + Environment.NewLine);
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                if (profile) return ProfileProbe.Run(args[0] == "--profile-write");
                var side = UpdateStartup.Side(args.Length == 0 ? "auto" : args[0]);
                if (!Probe && UpdateStartup.Forward(side, args)) return 0;
                using (var form = new PlayerForm(side))
                    Application.Run(form);
                return Result;
            }
            catch (Exception e)
            {
                if (Probe && Directory.Exists(Home)) Log("FAILED SETUP " + e.GetType().Name);
                if (!Probe && !selfTest && !profile)
                    MessageBox.Show("PocketReplay could not start. Extract the whole ZIP and check the Microsoft Edge WebView2 Runtime.\n\n" +
                        e.Message, "PocketReplay Desktop", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}
