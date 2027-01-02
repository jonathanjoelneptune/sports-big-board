using System;
using System.Drawing;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace PocketReplay.Desktop
{
    // The executable declares PerMonitorV2 so all bounds here use physical pixels.
    internal static class Placement
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct Rect
        {
            public int Left, Top, Right, Bottom;
        }

        [DllImport("dwmapi.dll")]
        private static extern int DwmGetWindowAttribute(IntPtr window, int attribute, out Rect value, int size);

        private static Rectangle VisibleFrame(Form form, Rectangle outer)
        {
            const int ExtendedFrameBounds = 9;
            Rect frame;
            if (DwmGetWindowAttribute(form.Handle, ExtendedFrameBounds, out frame, Marshal.SizeOf<Rect>()) != 0 ||
                frame.Right <= frame.Left || frame.Bottom <= frame.Top)
                return outer;
            return Rectangle.FromLTRB(frame.Left, frame.Top, frame.Right, frame.Bottom);
        }

        private static Rectangle Target(Rectangle screen, Rectangle work, Rectangle frame, string side)
        {
            int half = screen.Width / 2;
            int x = frame.Left + frame.Width / 2, y = frame.Top + frame.Height / 2;
            bool right = side == "right" || (side == "auto" && screen.Contains(x, y) && x > screen.Left + half);
            return new Rectangle(screen.Left + (right ? half : 0), work.Top, half, work.Height);
        }

        // Windows includes an invisible resize border in Form.Bounds. Measure each
        // edge separately so the visible border ends precisely at the midpoint.
        private static Rectangle Adjust(Rectangle target, Rectangle outer, Rectangle frame)
        {
            return Rectangle.FromLTRB(
                target.Left + outer.Left - frame.Left, target.Top + outer.Top - frame.Top,
                target.Right + outer.Right - frame.Right, target.Bottom + outer.Bottom - frame.Bottom);
        }

        public static void Apply(Form form, string side)
        {
            side = (side ?? "auto").ToLowerInvariant();
            if (side == "free" || form.IsDisposed || !form.IsHandleCreated) return;
            var matches = Screen.AllScreens.Where(s => s.Bounds.Width == 2560 && s.Bounds.Height == 720).ToArray();
            if (matches.Length != 1) return;

            form.WindowState = FormWindowState.Normal;
            var screen = matches[0];
            var target = Target(screen.Bounds, screen.WorkingArea, VisibleFrame(form, form.Bounds), side);
            form.Bounds = target;

            // Crossing displays can change DPI and the border sizes. Recheck a
            // bounded number of times on the UI thread, then leave resizing free.
            int attempts = 0;
            var timer = new Timer { Interval = 100 };
            timer.Tick += delegate
            {
                if (form.IsDisposed || !form.IsHandleCreated || form.WindowState != FormWindowState.Normal)
                {
                    timer.Dispose();
                    return;
                }
                var outer = form.Bounds;
                var frame = VisibleFrame(form, outer);
                if (frame != target) form.Bounds = Adjust(target, outer, frame);
                if (frame == target || ++attempts >= 4) timer.Dispose();
            };
            timer.Start();
        }

        public static void Test()
        {
            var screen = new Rectangle(-2560, -720, 2560, 720);
            var work = new Rectangle(-2560, -680, 2560, 648);
            var left = new Rectangle(-2560, -680, 1280, 648);
            var right = new Rectangle(-1280, -680, 1280, 648);
            if (Target(screen, work, right, "left") != left ||
                Target(screen, work, left, "right") != right ||
                Target(screen, work, right, "auto") != right ||
                Target(screen, work, screen, "auto") != left ||
                Target(screen, work, new Rectangle(100, 100, 900, 500), "auto") != left)
                throw new InvalidOperationException("Unexpected Xeneon Edge side or working area.");

            foreach (int border in new[] { 0, 8, 10 })
            {
                var frame = new Rectangle(100, 130, 900, 500);
                var outer = new Rectangle(100 - border, 130, 900 + 2 * border, 500 + border);
                var a = Adjust(left, outer, frame);
                var b = Adjust(right, outer, frame);
                if (a.Right - border != -1280 || b.Left + border != -1280 ||
                    a.Left + border != -2560 || b.Right - border != 0 ||
                    b.Top != work.Top || b.Bottom - border != work.Bottom)
                    throw new InvalidOperationException("Unexpected Xeneon Edge frame compensation.");
            }
        }
    }
}
