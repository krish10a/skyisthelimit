using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Shapes;
using WinSkydive.WinDriver.Core;
using WinSkydive.WinDriver.Models;

namespace WinSkydive.WinDriver.UI;

/// <summary>
/// Full virtual-desktop click-through overlay for Electric Cyan target reticles & guide badges.
/// Never steals focus (WS_EX_NOACTIVATE + WS_EX_TRANSPARENT + WS_EX_TOOLWINDOW).
/// </summary>
public partial class OverlayWindow : Window
{
    private const int GWL_EXSTYLE = -20;
    private const int WS_EX_TRANSPARENT = 0x00000020;
    private const int WS_EX_LAYERED = 0x00080000;
    private const int WS_EX_TOPMOST = 0x00000008;
    private const int WS_EX_TOOLWINDOW = 0x00000080;
    private const int WS_EX_NOACTIVATE = 0x08000000;

    [DllImport("user32.dll", SetLastError = true)]
    private static extern int GetWindowLong(IntPtr hWnd, int nIndex);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern int SetWindowLong(IntPtr hWnd, int nIndex, int dwNewLong);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool SetWindowPos(
        IntPtr hWnd,
        IntPtr hWndInsertAfter,
        int X,
        int Y,
        int cx,
        int cy,
        uint uFlags);

    private static readonly IntPtr HWND_TOPMOST = new(-1);
    private const uint SWP_NOACTIVATE = 0x0010;
    private const uint SWP_SHOWWINDOW = 0x0040;

    public OverlayWindow()
    {
        InitializeComponent();
        Loaded += (_, _) => SpanVirtualDesktop();
    }

    protected override void OnSourceInitialized(EventArgs e)
    {
        base.OnSourceInitialized(e);
        var hwnd = new WindowInteropHelper(this).Handle;
        int exStyle = GetWindowLong(hwnd, GWL_EXSTYLE);
        SetWindowLong(
            hwnd,
            GWL_EXSTYLE,
            exStyle | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW);
        SpanVirtualDesktop();
    }

    private void SpanVirtualDesktop()
    {
        var v = InputHooks.GetVirtualScreenBounds();
        var hwnd = new WindowInteropHelper(this).Handle;
        if (hwnd != IntPtr.Zero)
        {
            SetWindowPos(hwnd, HWND_TOPMOST, v.Left, v.Top, v.Width, v.Height, SWP_NOACTIVATE | SWP_SHOWWINDOW);
        }
    }

    private System.Windows.Point PhysicalToDip(int physX, int physY)
    {
        var v = InputHooks.GetVirtualScreenBounds();
        var source = PresentationSource.FromVisual(this);
        double relX = physX - v.Left;
        double relY = physY - v.Top;
        if (source?.CompositionTarget is not null)
        {
            var m = source.CompositionTarget.TransformFromDevice;
            return m.Transform(new System.Windows.Point(relX, relY));
        }
        return new System.Windows.Point(relX, relY);
    }

    public void ShowTarget(int physX, int physY, string? label = null)
    {
        Dispatcher.Invoke(() =>
        {
            var pt = PhysicalToDip(physX, physY);
            var accent = (System.Windows.Media.Brush)FindResource("AccentBrush");
            var well = (System.Windows.Media.Brush)FindResource("WellBrush");
            var textBrush = (System.Windows.Media.Brush)FindResource("TextPrimaryBrush");
            var monoFont = (System.Windows.Media.FontFamily)FindResource("UiFontFamily");

            const double ringSize = 44;
            var ring = new Ellipse
            {
                Width = ringSize,
                Height = ringSize,
                Stroke = accent,
                StrokeThickness = 2.5,
                Fill = System.Windows.Media.Brushes.Transparent,
                RenderTransformOrigin = new System.Windows.Point(0.5, 0.5),
                RenderTransform = new ScaleTransform(1.45, 1.45),
                Opacity = 0.95,
            };

            Canvas.SetLeft(ring, pt.X - ringSize / 2.0);
            Canvas.SetTop(ring, pt.Y - ringSize / 2.0);
            OverlayCanvas.Children.Add(ring);

            var scaleAnim = new DoubleAnimationUsingKeyFrames { Duration = TimeSpan.FromMilliseconds(450) };
            scaleAnim.KeyFrames.Add(new SplineDoubleKeyFrame(0.85, KeyTime.FromTimeSpan(TimeSpan.FromMilliseconds(150)), new KeySpline(0.2, 0.8, 0.2, 1)));
            scaleAnim.KeyFrames.Add(new SplineDoubleKeyFrame(1.55, KeyTime.FromTimeSpan(TimeSpan.FromMilliseconds(450)), new KeySpline(0.2, 0.8, 0.2, 1)));

            var fadeAnim = new DoubleAnimation(1.0, 0.0, TimeSpan.FromMilliseconds(500));
            fadeAnim.Completed += (_, _) => OverlayCanvas.Children.Remove(ring);

            var st = (ScaleTransform)ring.RenderTransform;
            st.BeginAnimation(ScaleTransform.ScaleXProperty, scaleAnim);
            st.BeginAnimation(ScaleTransform.ScaleYProperty, scaleAnim);
            ring.BeginAnimation(OpacityProperty, fadeAnim);

            if (!string.IsNullOrWhiteSpace(label))
            {
                var pill = new Border
                {
                    Background = well,
                    BorderBrush = accent,
                    BorderThickness = new Thickness(1),
                    CornerRadius = new CornerRadius(6),
                    Padding = new Thickness(8, 3, 8, 3),
                    Child = new TextBlock
                    {
                        Text = label,
                        Foreground = textBrush,
                        FontFamily = monoFont,
                        FontSize = 12,
                        FontWeight = FontWeights.SemiBold,
                    }
                };
                Canvas.SetLeft(pill, pt.X + 26);
                Canvas.SetTop(pill, pt.Y - 12);
                OverlayCanvas.Children.Add(pill);

                var labelFade = new DoubleAnimation(1.0, 0.0, TimeSpan.FromMilliseconds(750))
                {
                    BeginTime = TimeSpan.FromMilliseconds(200)
                };
                labelFade.Completed += (_, _) => OverlayCanvas.Children.Remove(pill);
                pill.BeginAnimation(OpacityProperty, labelFade);
            }
        });
    }

    public void ShowBadges(IReadOnlyList<OverlayBadgeItem> badges)
    {
        Dispatcher.Invoke(() =>
        {
            OverlayCanvas.Children.Clear();
            var accent = (System.Windows.Media.Brush)FindResource("AccentBrush");
            var onAccent = (System.Windows.Media.Brush)FindResource("TextOnAccentBrush");
            var uiFont = (System.Windows.Media.FontFamily)FindResource("UiFontFamily");

            foreach (var b in badges)
            {
                var pt = PhysicalToDip(b.X, b.Y);
                var badge = new Border
                {
                    Background = accent,
                    CornerRadius = new CornerRadius(6),
                    Padding = new Thickness(6, 2, 6, 2),
                    Child = new TextBlock
                    {
                        Text = b.Label,
                        Foreground = onAccent,
                        FontFamily = uiFont,
                        FontSize = 11,
                        FontWeight = FontWeights.Bold,
                    }
                };
                Canvas.SetLeft(badge, pt.X - 10);
                Canvas.SetTop(badge, pt.Y - 10);
                OverlayCanvas.Children.Add(badge);
            }
        });
    }

    public void ClearOverlay()
    {
        Dispatcher.Invoke(() => OverlayCanvas.Children.Clear());
    }
}
