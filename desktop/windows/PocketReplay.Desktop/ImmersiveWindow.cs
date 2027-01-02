using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace PocketReplay.Desktop
{
    internal sealed partial class PlayerForm
    {
        // Keep the original native resizing frame and system menu. Only remove
        // the caption. Neither edge hover nor playback changes the client size.
        private const int PopupStyle = unchecked((int)0x80000000);
        private const int CaptionStyle = 0x00C00000, ResizeStyle = 0x00040000;
        private const int NonClientLeftDown = 0x00A1, HitCaption = 2;
        private const int HideDelay = 450, TouchDelay = 3000;
        private readonly Timer fadeCaption = new Timer { Interval = 75 };
        private readonly Panel windowActions = new Panel { Visible = false };
        private readonly Label moveGrip = new Label {
            Text = "↔  Move", AccessibleName = "Drag to move PocketReplay", Visible = false,
            TextAlign = ContentAlignment.MiddleCenter, Cursor = Cursors.SizeAll
        };
        private readonly Button minimize = WindowButton("Minimize", "\uE921");
        private readonly Button maximize = WindowButton("Maximize", "\uE922");
        private readonly Button quit = WindowButton("Close", "\uE8BB");
        private bool captionKeyboard;
        private int lastInside, grace;
        private Font glyphs;

        protected override CreateParams CreateParams
        {
            get
            {
                var spec = base.CreateParams;
                // WS_POPUP keeps Windows from adding back the caption that
                // is implicit on a default overlapped top-level window.
                spec.Style = (spec.Style & ~CaptionStyle) | PopupStyle | ResizeStyle;
                return spec;
            }
        }

        [DllImport("user32.dll")]
        private static extern bool ReleaseCapture();

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern int GetWindowLong(IntPtr window, int index);

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern IntPtr SendMessage(IntPtr window, int message, IntPtr value, IntPtr position);

        private static Button WindowButton(string name, string glyph)
        {
            var button = new Button {
                Text = glyph, AccessibleName = name, ForeColor = Color.WhiteSmoke,
                FlatStyle = FlatStyle.Flat, UseVisualStyleBackColor = false
            };
            button.FlatAppearance.BorderSize = 0;
            button.FlatAppearance.MouseOverBackColor = Color.FromArgb(58,62,67);
            return button;
        }

        private void InstallCaption()
        {
            windowActions.BackColor = moveGrip.BackColor = Color.FromArgb(25,28,31);
            moveGrip.ForeColor = Color.WhiteSmoke;
            glyphs = new Font("Segoe MDL2 Assets", 10f);
            minimize.Font = maximize.Font = quit.Font = glyphs;
            quit.FlatAppearance.MouseOverBackColor = Color.FromArgb(188,45,48);
            windowActions.Controls.AddRange(new Control[] { minimize, maximize, quit });
            Controls.AddRange(new Control[] { windowActions, moveGrip });
            minimize.Click += delegate { HideCaption(); WindowState = FormWindowState.Minimized; };
            maximize.Click += delegate {
                HideCaption();
                WindowState = WindowState == FormWindowState.Maximized
                    ? FormWindowState.Normal : FormWindowState.Maximized;
            };
            quit.Click += delegate { Close(); };

            // Use the OS move loop so monitor crossing, DPI and snapping work.
            moveGrip.MouseDown += (_, e) => {
                if (e.Button != MouseButtons.Left) return;
                var point = moveGrip.PointToScreen(e.Location);
                ReleaseCapture();
                SendMessage(Handle, NonClientLeftDown, new IntPtr(HitCaption),
                    new IntPtr((point.X & 65535) | (point.Y << 16)));
            };
            fadeCaption.Tick += delegate {
                if (WindowState == FormWindowState.Minimized || accountBar.Visible) { HideCaption(); return; }
                if (captionKeyboard && windowActions.ContainsFocus) return;
                var point = PointToClient(Cursor.Position);
                // Touch can leave a synthetic cursor at the last tap.
                if (grace == HideDelay && (windowActions.Bounds.Contains(point) || moveGrip.Bounds.Contains(point)))
                    lastInside = Environment.TickCount;
                else if (unchecked(Environment.TickCount - lastInside) >= grace) HideCaption();
            };
            banner.MouseMove += (_, e) => {
                if (InCorner(e.Location, ClientSize.Width, DeviceDpi)) RevealCaption(false);
            };
            banner.MouseDown += (_, e) => {
                if (InCorner(e.Location, ClientSize.Width, DeviceDpi)) RevealCaption(true);
            };
            Resize += delegate { if (windowActions.Visible) LayoutCaption(); };
            DpiChanged += delegate { if (windowActions.Visible) LayoutCaption(); };
            Deactivate += delegate { HideCaption(); };
            app.KeyDown += CaptionKey;
            FormClosed += delegate { fadeCaption.Dispose(); glyphs.Dispose(); };
        }

        private void CaptionKey(object sender, KeyEventArgs e)
        {
            if (e.KeyData != Keys.F10 || accountBar.Visible) return;
            e.Handled = true;
            // Move focus after WebView2 returns from the keyboard callback.
            BeginInvoke((Action)(() => {
                if (!IsDisposed && !Disposing && ActiveForm == this) RevealCaption(false, true);
            }));
        }

        private static bool InCorner(Point p, int width, int dpi) =>
            p.X >= 0 && p.X < width && p.Y >= 0 && p.Y <= 24 * dpi / 96 &&
            (p.X <= 96 * dpi / 96 || p.X >= width - 144 * dpi / 96);

        private void LayoutCaption()
        {
            int button = Math.Min(48 * DeviceDpi / 96, ClientSize.Width / 5);
            if (button < 1) return;
            int height = Math.Min(button, 42 * DeviceDpi / 96);
            moveGrip.SetBounds(0, 0, 2 * button, height);
            windowActions.SetBounds(ClientSize.Width - 3 * button, 0, 3 * button, height);
            minimize.SetBounds(0, 0, button, height);
            maximize.SetBounds(button, 0, button, height);
            quit.SetBounds(2 * button, 0, button, height);
            bool full = WindowState == FormWindowState.Maximized;
            maximize.Text = full ? "\uE923" : "\uE922";
            maximize.AccessibleName = full ? "Restore" : "Maximize";
        }

        private void RevealCaption(bool touch, bool keyboard = false)
        {
            if (accountBar.Visible || closing.IsCancellationRequested ||
                WindowState == FormWindowState.Minimized) return;
            // Ignore a stale web hover after a quick sweep across a corner.
            if (!touch && !keyboard && !InCorner(PointToClient(Cursor.Position), ClientSize.Width, DeviceDpi)) return;
            LayoutCaption();
            lastInside = Environment.TickCount;
            grace = touch ? TouchDelay : HideDelay;
            captionKeyboard = keyboard;
            moveGrip.BringToFront();
            windowActions.BringToFront();
            moveGrip.Visible = windowActions.Visible = true;
            fadeCaption.Start();
            if (keyboard) minimize.Focus();
        }

        private void HideCaption()
        {
            fadeCaption.Stop();
            var focused = windowActions.ContainsFocus;
            moveGrip.Visible = windowActions.Visible = false;
            captionKeyboard = false;
            if (focused && ActiveForm == this && !accountBar.Visible && !closing.IsCancellationRequested)
                app.Focus();
        }

        protected override bool ProcessCmdKey(ref Message message, Keys keys)
        {
            if (keys == Keys.Escape && windowActions.Visible) { HideCaption(); return true; }
            if (keys == Keys.F10 && !accountBar.Visible) { RevealCaption(false, true); return true; }
            return base.ProcessCmdKey(ref message, keys);
        }

        internal static void TestCaption()
        {
            foreach (var dpi in new[] { 96, 120, 144, 192 })
            {
                if (!InCorner(new Point(2, 2), 1280, dpi) ||
                    !InCorner(new Point(1279, 24*dpi/96), 1280, dpi) ||
                    InCorner(new Point(640, 2), 1280, dpi) ||
                    InCorner(new Point(-1, 3), 1280, dpi) ||
                    InCorner(new Point(1280, 3), 1280, dpi) ||
                    InCorner(new Point(1279, 25*dpi/96), 1280, dpi))
                    throw new InvalidOperationException("Window control bounds failed.");
            }
        }

        // Run on the actual Windows release runner before testing live ESPN.
        private void VerifyCaption()
        {
            const int WindowStyle = -16;
            var style = GetWindowLong(Handle, WindowStyle);
            var original = app.Bounds;
            if ((style & CaptionStyle) != 0 || (style & ResizeStyle) == 0 ||
                windowActions.Visible || moveGrip.Visible) throw new InvalidOperationException();
            RevealCaption(true);
            if (!windowActions.Visible || !moveGrip.Visible || app.Bounds != original ||
                windowActions.Right != ClientSize.Width || moveGrip.Right > windowActions.Left ||
                windowActions.Controls.Count != 3) throw new InvalidOperationException();
            HideCaption();
            if (windowActions.Visible || moveGrip.Visible || app.Bounds != original)
                throw new InvalidOperationException();
            Program.Log("PASS immersive startup, native window controls and stable player bounds");
        }
    }
}
