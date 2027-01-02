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
        internal static int Result = 1;
        internal static void Log(string message)
        {
            if (!Probe) return;
            File.AppendAllText(Path.Combine(Home, "NBA-test.txt"), message + Environment.NewLine);
        }

        [STAThread]
        private static int Main(string[] args)
        {
            Probe = Array.IndexOf(args, "--test-nba") >= 0;
            var selfTest = Array.IndexOf(args, "--self-test") >= 0;
            try
            {
                if (selfTest || Probe)
                {
                    Placement.Test();
                    Policy.Test();
                    if (selfTest) return 0;
                }
                Directory.CreateDirectory(Home);
                if (Probe)
                {
                    File.WriteAllText(Path.Combine(Home,"NBA-test.txt"),
                        "PocketReplay Desktop 0.7.0 | " + DateTime.UtcNow.ToString("u") + Environment.NewLine);
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (var form = new PlayerForm(args.Length == 0 ? "auto" : args[0]))
                    Application.Run(form);
                return Result;
            }
            catch (Exception e)
            {
                if (Probe && Directory.Exists(Home)) Log("FAILED SETUP " + e.GetType().Name);
                if (!Probe && !selfTest)
                    MessageBox.Show("PocketReplay could not start. Extract the whole ZIP and check the Microsoft Edge WebView2 Runtime.\n\n" +
                        e.Message, "PocketReplay Desktop", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }
    }
}
