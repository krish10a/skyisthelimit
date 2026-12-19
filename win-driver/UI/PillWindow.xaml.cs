using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Threading;
using WinSkydive.WinDriver.Core;

namespace WinSkydive.WinDriver.UI;

public partial class PillWindow : Window
{
    private const double CollapsedWidth = 240;
    private const double ExpandedWidth = 320;
    private const double ListeningMinWidth = 190;
    private const double SheetWidth = 352;
    private const int ShrinkDelayMs = 430;

    private static readonly KeySpline OpenskyEaseOut = new(0.2, 0.8, 0.2, 1.0);

    private readonly DispatcherTimer _shrinkTimer;
    private readonly Storyboard? _spinnerStoryboard;
    private GlobalHotkeyManager? _hotkeys;
    private string _currentState = "collapsed";
    private string _voiceMode = "local";
    private bool _showReticles = true;
    private bool _echoGate = true;
    private string? _activeReviewId;
    private double _anchorCenterX;
    private double _anchorTopY;
    private bool _anchored;

    public event Action<string>? CommandSubmitted;
    public event Action<string, bool>? ReviewDecided;
    public event Action<string>? AbortRequested;
    public event Action<string>? VoiceToggleRequested;
    public event Action<string?, bool?, bool?>? SettingsChanged;
    public event Action? QuitRequested;

    public PillWindow()
    {
        InitializeComponent();
        _spinnerStoryboard = TryFindResource("SpinnerStoryboard") as Storyboard;

        _shrinkTimer = new DispatcherTimer
        {
            Interval = TimeSpan.FromMilliseconds(ShrinkDelayMs)
        };
        _shrinkTimer.Tick += (_, _) =>
        {
            _shrinkTimer.Stop();
            double targetW = TargetWidthForState(_currentState);
            Width = targetW;
            RepositionToAnchor(targetW);
        };

        Loaded += (_, _) =>
        {
            AnchorTopCenter();
            UpdateModeButtons();
            BadgeDriver.Text = $"WinDriver: {(ShellLauncher.IsElevated() ? "Elevated" : "Std")} (PerMonitorV2)";
            _hotkeys = new GlobalHotkeyManager(
                onToggle: () => Dispatcher.Invoke(ToggleExpand),
                onEscape: () => Dispatcher.Invoke(() => AbortRequested?.Invoke("hotkey_escape")),
                onVoiceToggle: () => Dispatcher.Invoke(() => VoiceToggleRequested?.Invoke("hotkey")));
            _hotkeys.Attach(this);
        };

        Closed += (_, _) =>
        {
            _shrinkTimer.Stop();
            _hotkeys?.Dispose();
        };

        MouseEnter += (_, _) =>
        {
            if (_currentState == "collapsed")
                SetState("idle");
        };
    }

    private void AnchorTopCenter()
    {
        var workArea = SystemParameters.WorkArea;
        _anchorCenterX = workArea.Left + workArea.Width / 2.0;
        _anchorTopY = workArea.Top + 7.0;
        _anchored = true;
        RepositionToAnchor(CollapsedWidth);
    }

    private void RepositionToAnchor(double targetWidth)
    {
        if (!_anchored) return;
        var workArea = SystemParameters.WorkArea;
        double left = Math.Max(workArea.Left, Math.Min(_anchorCenterX - targetWidth / 2.0, workArea.Right - targetWidth));
        double top = Math.Max(workArea.Top, Math.Min(_anchorTopY, workArea.Bottom - 60));
        Left = left;
        Top = top;
    }

    private double TargetWidthForState(string state) => state switch
    {
        "idle" => ExpandedWidth,
        "listening" => string.IsNullOrWhiteSpace(PartialTextBlock.Text)
            ? ListeningMinWidth
            : Math.Clamp(PartialTextBlock.Text.Length * 7.2 + 180, 220, 400),
        "busy" => SheetWidth,
        "review_sheet" => SheetWidth,
        "settings" => SheetWidth,
        "error" => SheetWidth,
        _ => CollapsedWidth,
    };

    public void ToggleExpand()
    {
        if (!IsVisible) Show();
        if (_currentState == "collapsed")
        {
            SetState("idle");
            Activate();
            CommandInput.Focus();
        }
        else if (_currentState == "idle")
        {
            if (IsActive && string.IsNullOrWhiteSpace(CommandInput.Text))
                SetState("collapsed");
            else
            {
                Activate();
                CommandInput.Focus();
            }
        }
        else
        {
            Activate();
        }
    }

    public void SetState(string state, string? statusText = null, string? gear = null)
    {
        Dispatcher.Invoke(() =>
        {
            string normalized = state.Trim().ToLowerInvariant();
            if (normalized is not ("collapsed" or "idle" or "listening" or "busy" or "review_sheet" or "settings" or "error"))
                normalized = "idle";

            _currentState = normalized;

            // Escape armed dynamically ONLY during busy, review_sheet, or listening.
            _hotkeys?.SetEscapeArmed(normalized is "busy" or "review_sheet" or "listening");

            bool showInput = normalized == "idle";
            bool showHint = normalized == "collapsed";
            bool showWave = normalized == "listening";
            bool showStatus = normalized is "busy" or "error" or "review_sheet";
            bool showSpinner = normalized == "busy";
            bool showGear = normalized is "idle" or "settings";

            HintLabel.Visibility = showHint ? Visibility.Visible : Visibility.Collapsed;
            CommandInput.Visibility = showInput ? Visibility.Visible : Visibility.Collapsed;
            WaveformPanel.Visibility = showWave ? Visibility.Visible : Visibility.Collapsed;
            StatusText.Visibility = showStatus ? Visibility.Visible : Visibility.Collapsed;
            SpinnerHost.Visibility = showSpinner ? Visibility.Visible : Visibility.Collapsed;
            GearBtn.Visibility = showGear ? Visibility.Visible : Visibility.Collapsed;
            SettingsSheet.Visibility = normalized == "settings" ? Visibility.Visible : Visibility.Collapsed;

            if (normalized != "review_sheet")
                ReviewSheet.Visibility = Visibility.Collapsed;

            if (showSpinner)
                _spinnerStoryboard?.Begin(this, true);
            else
                _spinnerStoryboard?.Stop(this);

            if (normalized == "listening")
            {
                bool live = _voiceMode == "live";
                BrandDot.Fill = (System.Windows.Media.Brush)FindResource(live ? "StatusOkBrush" : "AccentBrush");
                PartialTextBlock.Text = statusText ?? string.Empty;
                ActionIcon.Text = "■";
                ActionIcon.Foreground = (System.Windows.Media.Brush)FindResource("StatusStopBrush");
                ActionBtn.ToolTip = "Stop listening (Esc)";
            }
            else if (normalized == "busy")
            {
                BrandDot.Fill = (System.Windows.Media.Brush)FindResource("StatusInfoBrush");
                string prefix = string.IsNullOrWhiteSpace(gear) ? "" : $"{gear} · ";
                StatusText.Text = string.IsNullOrWhiteSpace(statusText) ? $"{prefix}Working…" : $"{prefix}{statusText}";
                ActionIcon.Text = "■";
                ActionIcon.Foreground = (System.Windows.Media.Brush)FindResource("StatusStopBrush");
                ActionBtn.ToolTip = "Abort (Esc)";
            }
            else if (normalized == "error")
            {
                BrandDot.Fill = (System.Windows.Media.Brush)FindResource("StatusStopBrush");
                StatusText.Text = string.IsNullOrWhiteSpace(statusText) ? "Error" : statusText;
                ActionIcon.Text = "↵";
                ActionIcon.Foreground = (System.Windows.Media.Brush)FindResource("AccentBrush");
                ActionBtn.ToolTip = "Open prompt";
            }
            else if (normalized == "review_sheet")
            {
                BrandDot.Fill = (System.Windows.Media.Brush)FindResource("StatusWarnBrush");
                StatusText.Text = string.IsNullOrWhiteSpace(statusText) ? "Waiting for approval…" : statusText;
                ActionIcon.Text = "■";
                ActionIcon.Foreground = (System.Windows.Media.Brush)FindResource("StatusStopBrush");
                ActionBtn.ToolTip = "Cancel";
            }
            else
            {
                BrandDot.Fill = (System.Windows.Media.Brush)FindResource("AccentBrush");
                ActionIcon.Text = "🎙";
                ActionIcon.Foreground = (System.Windows.Media.Brush)FindResource("AccentBrush");
                ActionBtn.ToolTip = "Toggle voice (Ctrl+Shift+Space)";
            }

            if (normalized == "idle")
                CommandInput.Focus();

            AnimatePillWidth(TargetWidthForState(normalized));
        });
    }

    public void SetVoiceLevel(double rms, string? partialText = null, string? mode = null)
    {
        Dispatcher.Invoke(() =>
        {
            if (!string.IsNullOrWhiteSpace(mode))
            {
                _voiceMode = mode.Trim().ToLowerInvariant() == "live" ? "live" : "local";
                UpdateModeButtons();
            }

            double clamped = Math.Clamp(rms, 0.0, 1.0);
            double[] weights = [0.45, 0.85, 1.0, 0.78, 0.5];
            FrameworkElement[] bars = [WaveBar1, WaveBar2, WaveBar3, WaveBar4, WaveBar5];
            for (int i = 0; i < bars.Length; i++)
            {
                double h = 4.0 + clamped * 20.0 * weights[i];
                bars[i].Height = Math.Clamp(h, 4.0, 24.0);
            }

            if (partialText is not null)
            {
                PartialTextBlock.Text = partialText;
                if (_currentState == "listening")
                    AnimatePillWidth(TargetWidthForState("listening"));
            }
        });
    }

    public void UpdateStatus(
        bool browserConnected,
        bool voiceReady,
        string voiceMode,
        bool liveActive,
        bool showReticles,
        bool echoGate)
    {
        Dispatcher.Invoke(() =>
        {
            _voiceMode = voiceMode == "live" ? "live" : "local";
            _showReticles = showReticles;
            _echoGate = echoGate;

            ReticlesCheck.IsChecked = showReticles;
            EchoGateCheck.IsChecked = echoGate;
            UpdateModeButtons();

            BadgeBrowser.Text = $"BrowserExt: {(browserConnected ? "Connected" : "Offline")}";
            BadgeBrowser.Foreground = (System.Windows.Media.Brush)FindResource(browserConnected ? "StatusOkBrush" : "TextMutedBrush");

            BadgeVoice.Text = $"Voice Engine: {(voiceReady ? "Ready (CPU)" : "Loading")}";
            BadgeVoice.Foreground = (System.Windows.Media.Brush)FindResource(voiceReady ? "StatusOkBrush" : "TextMutedBrush");

            BadgeLive.Text = $"Gemini Live: {(liveActive ? "Streaming" : "Idle")}";
            BadgeLive.Foreground = (System.Windows.Media.Brush)FindResource(liveActive ? "StatusOkBrush" : "TextMutedBrush");
        });
    }

    private void UpdateModeButtons()
    {
        bool live = _voiceMode == "live";
        var accent = (System.Windows.Media.Brush)FindResource("AccentBrush");
        var onAccent = (System.Windows.Media.Brush)FindResource("TextOnAccentBrush");
        var fill = (System.Windows.Media.Brush)FindResource("FillBrush");
        var primary = (System.Windows.Media.Brush)FindResource("TextPrimaryBrush");

        ModeLocalBtn.Background = live ? fill : accent;
        ModeLocalBtn.Foreground = live ? primary : onAccent;
        ModeLiveBtn.Background = live ? accent : fill;
        ModeLiveBtn.Foreground = live ? onAccent : primary;
    }

    public void ShowReview(string reviewId, string summary, string? detail = null)
    {
        Dispatcher.Invoke(() =>
        {
            _activeReviewId = reviewId;
            ReviewSummary.Text = summary;
            if (!string.IsNullOrWhiteSpace(detail))
            {
                ReviewDetail.Text = detail;
                ReviewDetailBox.Visibility = Visibility.Visible;
            }
            else
            {
                ReviewDetailBox.Visibility = Visibility.Collapsed;
            }
            ReviewSheet.Visibility = Visibility.Visible;
            SetState("review_sheet", "Tier 2 · Confirmation required");
            Activate();
        });
    }

    public void HideReview(string? reviewId = null)
    {
        Dispatcher.Invoke(() =>
        {
            if (reviewId is not null && _activeReviewId is not null && reviewId != _activeReviewId)
                return;
            _activeReviewId = null;
            ReviewSheet.Visibility = Visibility.Collapsed;
            if (_currentState == "review_sheet")
                SetState("idle");
        });
    }

    private void AnimatePillWidth(double targetWidth)
    {
        _shrinkTimer.Stop();
        if (targetWidth > Width)
        {
            Width = targetWidth;
            RepositionToAnchor(targetWidth);
        }
        var anim = new DoubleAnimationUsingKeyFrames
        {
            Duration = TimeSpan.FromMilliseconds(400)
        };
        anim.KeyFrames.Add(new SplineDoubleKeyFrame(targetWidth, KeyTime.FromPercent(1.0), OpenskyEaseOut));
        BarRoot.BeginAnimation(WidthProperty, anim);

        if (targetWidth < Width)
            _shrinkTimer.Start();
    }

    private void SubmitCurrentCommand()
    {
        string text = CommandInput.Text.Trim();
        if (string.IsNullOrEmpty(text)) return;
        CommandInput.Text = string.Empty;
        SetState("busy", text, "Routing");
        CommandSubmitted?.Invoke(text);
    }

    private void DragHandle_MouseLeftButtonDown(object sender, MouseButtonEventArgs e)
    {
        if (e.ButtonState == MouseButtonState.Pressed)
        {
            DragMove();
            _anchorCenterX = Left + Width / 2.0;
            _anchorTopY = Top;
        }
    }

    private void HintLabel_MouseLeftButtonDown(object sender, MouseButtonEventArgs e)
    {
        SetState("idle");
        Activate();
        CommandInput.Focus();
    }

    private void CommandInput_KeyDown(object sender, System.Windows.Input.KeyEventArgs e)
    {
        if (e.Key == Key.Enter)
        {
            e.Handled = true;
            SubmitCurrentCommand();
        }
        else if (e.Key == Key.Escape)
        {
            e.Handled = true;
            SetState("collapsed");
        }
    }

    private void GearBtn_Click(object sender, RoutedEventArgs e)
    {
        SetState(_currentState == "settings" ? "idle" : "settings");
    }

    private void ActionBtn_Click(object sender, RoutedEventArgs e)
    {
        if (_currentState == "busy")
        {
            AbortRequested?.Invoke("ui_cancel");
        }
        else if (_currentState == "listening")
        {
            VoiceToggleRequested?.Invoke("button");
        }
        else if (_currentState == "review_sheet" && _activeReviewId is not null)
        {
            var id = _activeReviewId;
            HideReview(id);
            ReviewDecided?.Invoke(id, false);
        }
        else
        {
            VoiceToggleRequested?.Invoke("button");
        }
    }

    private void AllowReviewBtn_Click(object sender, RoutedEventArgs e)
    {
        if (_activeReviewId is null) return;
        var id = _activeReviewId;
        HideReview(id);
        ReviewDecided?.Invoke(id, true);
    }

    private void CancelReviewBtn_Click(object sender, RoutedEventArgs e)
    {
        if (_activeReviewId is null) return;
        var id = _activeReviewId;
        HideReview(id);
        ReviewDecided?.Invoke(id, false);
    }

    private void ModeLocalBtn_Click(object sender, RoutedEventArgs e)
    {
        _voiceMode = "local";
        UpdateModeButtons();
        SettingsChanged?.Invoke("local", null, null);
    }

    private void ModeLiveBtn_Click(object sender, RoutedEventArgs e)
    {
        _voiceMode = "live";
        UpdateModeButtons();
        SettingsChanged?.Invoke("live", null, null);
    }

    private void SettingsToggle_Click(object sender, RoutedEventArgs e)
    {
        _showReticles = ReticlesCheck.IsChecked == true;
        _echoGate = EchoGateCheck.IsChecked == true;
        SettingsChanged?.Invoke(null, _showReticles, _echoGate);
    }

    private void QuitBtn_Click(object sender, RoutedEventArgs e)
    {
        QuitRequested?.Invoke();
    }
}
