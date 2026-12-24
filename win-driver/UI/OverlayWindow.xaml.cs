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
    private const uint WDA_EXCLUDEFROMCAPTURE = 0x00000011;

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool SetWindowDisplayAffinity(IntPtr hWnd, uint dwAffinity);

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
        try { SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE); } catch { }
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

    public void ShowReviewPointer(int physX, int physY, string? label = null)
    {
        Dispatcher.Invoke(() =>
        {
            ClearReviewPointer();
            var pt = PhysicalToDip(physX, physY);
            var amber = new SolidColorBrush(System.Windows.Media.Color.FromArgb(0xEE, 0xFB, 0xBF, 0x24));
            var amberFill = new SolidColorBrush(System.Windows.Media.Color.FromArgb(0x28, 0xFB, 0xBF, 0x24));
            var bg = new SolidColorBrush(System.Windows.Media.Color.FromArgb(0xCC, 0x1A, 0x14, 0x08));
            var textBrush = new SolidColorBrush(System.Windows.Media.Color.FromArgb(0xFF, 0xFD, 0xE6, 0x8A));

            const double ringSize = 52;
            var ring = new Ellipse
            {
                Tag = "review_pointer",
                Width = ringSize,
                Height = ringSize,
                Stroke = amber,
                StrokeThickness = 2.5,
                Fill = amberFill,
                RenderTransformOrigin = new System.Windows.Point(0.5, 0.5),
                RenderTransform = new ScaleTransform(1.0, 1.0),
            };
            Canvas.SetLeft(ring, pt.X - ringSize / 2.0);
            Canvas.SetTop(ring, pt.Y - ringSize / 2.0);
            OverlayCanvas.Children.Add(ring);

            var pulse = new DoubleAnimation(0.92, 1.25, TimeSpan.FromMilliseconds(750))
            {
                AutoReverse = true,
                RepeatBehavior = RepeatBehavior.Forever,
                EasingFunction = new SineEase { EasingMode = EasingMode.EaseInOut },
            };
            var st = (ScaleTransform)ring.RenderTransform;
            st.BeginAnimation(ScaleTransform.ScaleXProperty, pulse);
            st.BeginAnimation(ScaleTransform.ScaleYProperty, pulse);

            if (!string.IsNullOrWhiteSpace(label))
            {
                var pill = new Border
                {
                    Tag = "review_pointer",
                    Background = bg,
                    BorderBrush = amber,
                    BorderThickness = new Thickness(1),
                    CornerRadius = new CornerRadius(8),
                    Padding = new Thickness(9, 4, 9, 4),
                    Child = new TextBlock
                    {
                        Text = label,
                        Foreground = textBrush,
                        FontSize = 12,
                        FontWeight = FontWeights.SemiBold,
                    }
                };
                Canvas.SetLeft(pill, pt.X + 30);
                Canvas.SetTop(pill, pt.Y - 14);
                OverlayCanvas.Children.Add(pill);
            }
        });
    }

    public void ClearReviewPointer()
    {
        Dispatcher.Invoke(() =>
        {
            for (int i = OverlayCanvas.Children.Count - 1; i >= 0; i--)
            {
                if (OverlayCanvas.Children[i] is FrameworkElement fe && Equals(fe.Tag, "review_pointer"))
                    OverlayCanvas.Children.RemoveAt(i);
            }
        });
    }

    public void SetEdgeGlow(bool active)
    {
        Dispatcher.Invoke(() =>
        {
            for (int i = OverlayCanvas.Children.Count - 1; i >= 0; i--)
            {
                if (OverlayCanvas.Children[i] is FrameworkElement fe && Equals(fe.Tag, "edge_glow"))
                    OverlayCanvas.Children.RemoveAt(i);
            }
            if (!active) return;

            var v = InputHooks.GetVirtualScreenBounds();
            var source = PresentationSource.FromVisual(this);
            double w = v.Width;
            double h = v.Height;
            if (source?.CompositionTarget is not null)
            {
                var m = source.CompositionTarget.TransformFromDevice;
                var sz = m.Transform(new System.Windows.Point(v.Width, v.Height));
                w = sz.X;
                h = sz.Y;
            }

            var border = new Border
            {
                Tag = "edge_glow",
                Width = w,
                Height = h,
                BorderBrush = new SolidColorBrush(System.Windows.Media.Color.FromArgb(0x88, 0xFB, 0xBF, 0x24)),
                BorderThickness = new Thickness(3),
                Background = System.Windows.Media.Brushes.Transparent,
                IsHitTestVisible = false,
            };
            Canvas.SetLeft(border, 0);
            Canvas.SetTop(border, 0);
            OverlayCanvas.Children.Add(border);
        });
    }

    public void Annotate(System.Text.Json.JsonElement? items)
    {
        if (items is null || items.Value.ValueKind != System.Text.Json.JsonValueKind.Array)
            return;

        Dispatcher.Invoke(() =>
        {
            foreach (var el in items.Value.EnumerateArray())
            {
                string kind = el.TryGetProperty("kind", out var kProp) ? (kProp.GetString() ?? "label") : "label";
                int x = el.TryGetProperty("x", out var xp) ? xp.GetInt32() : 0;
                int y = el.TryGetProperty("y", out var yp) ? yp.GetInt32() : 0;
                int w = el.TryGetProperty("width", out var wp) ? wp.GetInt32() : 40;
                int h = el.TryGetProperty("height", out var hp) ? hp.GetInt32() : 40;
                int ttlMs = el.TryGetProperty("ttl_ms", out var tp) ? Math.Clamp(tp.GetInt32(), 200, 15000) : 2500;
                string text = el.TryGetProperty("text", out var txp) ? (txp.GetString() ?? "") : "";
                string colorName = el.TryGetProperty("color", out var cp) ? (cp.GetString() ?? "cyan") : "cyan";

                var stroke = colorName.ToLowerInvariant() switch
                {
                    "amber" => new SolidColorBrush(System.Windows.Media.Color.FromArgb(0xEE, 0xFB, 0xBF, 0x24)),
                    "rose" => new SolidColorBrush(System.Windows.Media.Color.FromArgb(0xEE, 0xFB, 0x71, 0x85)),
                    _ => new SolidColorBrush(System.Windows.Media.Color.FromArgb(0xEE, 0x22, 0xD3, 0xEE)),
                };
                var pt = PhysicalToDip(x, y);
                FrameworkElement node;

                if (kind == "box")
                {
                    node = new Border
                    {
                        Tag = "annotation",
                        Width = Math.Max(8, w),
                        Height = Math.Max(8, h),
                        BorderBrush = stroke,
                        BorderThickness = new Thickness(2),
                        CornerRadius = new CornerRadius(6),
                        Background = System.Windows.Media.Brushes.Transparent,
                    };
                    Canvas.SetLeft(node, pt.X);
                    Canvas.SetTop(node, pt.Y);
                }
                else if (kind == "circle")
                {
                    double d = Math.Max(16, w);
                    node = new Ellipse
                    {
                        Tag = "annotation",
                        Width = d,
                        Height = d,
                        Stroke = stroke,
                        StrokeThickness = 2,
                        Fill = System.Windows.Media.Brushes.Transparent,
                    };
                    Canvas.SetLeft(node, pt.X - d / 2.0);
                    Canvas.SetTop(node, pt.Y - d / 2.0);
                }
                else
                {
                    node = new Border
                    {
                        Tag = "annotation",
                        Background = new SolidColorBrush(System.Windows.Media.Color.FromArgb(0xCC, 0x0F, 0x14, 0x1E)),
                        BorderBrush = stroke,
                        BorderThickness = new Thickness(1),
                        CornerRadius = new CornerRadius(8),
                        Padding = new Thickness(8, 4, 8, 4),
                        Child = new TextBlock
                        {
                            Text = string.IsNullOrEmpty(text) ? kind : text,
                            Foreground = System.Windows.Media.Brushes.White,
                            FontSize = 12,
                        }
                    };
                    Canvas.SetLeft(node, pt.X);
                    Canvas.SetTop(node, pt.Y);
                }

                OverlayCanvas.Children.Add(node);
                var fade = new DoubleAnimation(1.0, 0.0, TimeSpan.FromMilliseconds(300))
                {
                    BeginTime = TimeSpan.FromMilliseconds(Math.Max(100, ttlMs - 300)),
                };
                var captured = node;
                fade.Completed += (_, _) => OverlayCanvas.Children.Remove(captured);
                node.BeginAnimation(OpacityProperty, fade);
            }
        });
    }

    public void ClearOverlay()
    {
        Dispatcher.Invoke(() => OverlayCanvas.Children.Clear());
    }
}
