using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Windows;
using System.Windows.Interop;
using Microsoft.Web.WebView2.Core;
using WinSkydive.WinDriver.Core;

namespace WinSkydive.WinDriver.UI;

/// <summary>
/// Hosts Sky is the Limit's exact HTML/CSS/SVG/JS renderer natively inside WPF via WebView2CompositionControl
/// (true per-pixel alpha transparency, zero Electron/Node overhead, native Win32 drag).
/// </summary>
/// <remarks>
/// Glassmorphism &amp; DWM Decision:
/// We intentionally use pure CSS/SVG frosted glassmorphism inside WebView2CompositionControl
/// (AllowsTransparency="True", Background="Transparent", DefaultBackgroundColor=Color.Transparent)
/// and avoid Win32 DWM backdrop APIs (DwmEnableBlurBehindWindow, DWMWA_SYSTEMBACKDROP_TYPE,
/// DWMWA_WINDOW_CORNER_PREFERENCE). DWM Acrylic/Mica on a dynamically resizing layered WPF
/// WebView2CompositionControl ignores CSS border-radius, producing rectangular blur-box artifacts
/// around the rounded pill, black frame flashes during RepositionToAnchor resize transitions
/// (240 -> 320 -> 352 px), and broken click-through transparency outside #bar.
/// </remarks>
public partial class PillWindow : Window
{
    private const int WM_NCLBUTTONDOWN = 0x00A1;
    private const int HT_CAPTION = 0x0002;
    private const double DefaultWidth = 240;
    private const double DefaultHeight = 42;

    [DllImport("user32.dll")]
    private static extern bool ReleaseCapture();

    [DllImport("user32.dll")]
    private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

    private GlobalHotkeyManager? _hotkeys;
    private string _currentState = "collapsed";
    private string? _preReviewState;
    private string _voiceMode = "live";
    private string? _activeReviewId;
    private double _anchorCenterX;
    private double _anchorTopY;
    private bool _anchored;
    private volatile bool _webReady;
    private volatile bool _uiLoaded;
    private readonly Queue<string> _pendingScripts = new();
    private string? _pendingAudioJson;
    private int _audioDispatchScheduled;
    private TaskCompletionSource<bool>? _reloadTcs;

    public bool IsWebViewReady => _uiLoaded;
    public int JsErrorCount { get; private set; }

    public event Action<string>? CommandSubmitted;
    public event Action<string, bool>? ReviewDecided;
    public event Action<string>? AbortRequested;
    public event Action<string>? VoiceToggleRequested;
    public event Action<string?, bool?, bool?>? SettingsChanged;
    public event Action? QuitRequested;
    public event Action? ReindexRequested;
    public event Action? OpenLogsRequested;
    public event Action<string>? ButtonClicked;

    public PillWindow()
    {
        InitializeComponent();

        Loaded += async (_, _) =>
        {
            AnchorTopCenter();
            _hotkeys = new GlobalHotkeyManager(
                onToggle: () => Dispatcher.Invoke(ToggleExpand),
                onEscape: () => Dispatcher.Invoke(() => AbortRequested?.Invoke("hotkey_escape")),
                onVoiceToggle: () => Dispatcher.Invoke(() => VoiceToggleRequested?.Invoke("hotkey")));
            _hotkeys.Attach(this);
            await InitWebViewAsync();
        };

        Closed += (_, _) =>
        {
            _webReady = false;
            _uiLoaded = false;
            Interlocked.Exchange(ref _reloadTcs, null)?.TrySetCanceled();
            _hotkeys?.Dispose();
        };
    }

    private void AnchorTopCenter()
    {
        var workArea = SystemParameters.WorkArea;
        _anchorCenterX = workArea.Left + workArea.Width / 2.0;
        _anchorTopY = workArea.Top + 7.0;
        _anchored = true;
        RepositionToAnchor(DefaultWidth, DefaultHeight);
    }

    private void RepositionToAnchor(double targetWidth, double targetHeight)
    {
        if (!_anchored) return;
        var workArea = SystemParameters.WorkArea;
        double w = Math.Clamp(targetWidth, 180, Math.Min(workArea.Width, 480));
        double h = Math.Clamp(targetHeight, DefaultHeight, workArea.Height - 24);
        Width = w;
        Height = h;
        Left = Math.Max(workArea.Left, Math.Min(_anchorCenterX - w / 2.0, workArea.Right - w));
        Top = Math.Max(workArea.Top, Math.Min(_anchorTopY, workArea.Bottom - h));
    }

    private async Task InitWebViewAsync()
    {
        try
        {
            string profileDir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "WinSkydive",
                "webview2_profile");
            Directory.CreateDirectory(profileDir);

            WebView.DefaultBackgroundColor = Color.Transparent;

            var env = await CoreWebView2Environment.CreateAsync(userDataFolder: profileDir);
            await WebView.EnsureCoreWebView2Async(env);

            var core = WebView.CoreWebView2;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.IsZoomControlEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
#if !DEBUG
            core.Settings.AreDevToolsEnabled = false;
#endif

            string uiFolder = Path.Combine(AppContext.BaseDirectory, "UI", "sky-ui");
            core.SetVirtualHostNameToFolderMapping(
                "skyisthelimit.local",
                uiFolder,
                CoreWebView2HostResourceAccessKind.Allow);

            core.WebMessageReceived += OnWebMessageReceived;
            core.NavigationStarting += (_, _) =>
            {
                _uiLoaded = false;
            };
            core.NavigationCompleted += (_, args) =>
            {
                if (!args.IsSuccess)
                {
                    Console.Error.WriteLine($"[PillWindow] Navigation failed: {args.WebErrorStatus}");
                    Interlocked.Exchange(ref _reloadTcs, null)?.TrySetResult(false);
                }
                else
                {
                    Console.WriteLine("[PillWindow] Loaded https://skyisthelimit.local/index.html via WebView2CompositionControl");
                }
            };

            _webReady = true;
            core.Navigate("https://skyisthelimit.local/index.html");
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[PillWindow] WebView2 init failed: {ex.Message}");
        }
    }

    private void OnWebMessageReceived(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        try
        {
            using var doc = JsonDocument.Parse(e.TryGetWebMessageAsString());
            var root = doc.RootElement;
            string type = root.TryGetProperty("type", out var t) ? t.GetString() ?? "" : "";
            var payload = root.TryGetProperty("payload", out var p) ? p : default;

            switch (type)
            {
                case "ui.ready":
                    _uiLoaded = true;
                    FlushPendingScripts();
                    Interlocked.Exchange(ref _reloadTcs, null)?.TrySetResult(true);
                    break;

                case "window.resize":
                {
                    double w = payload.TryGetProperty("width", out var we) ? we.GetDouble() : DefaultWidth;
                    double h = payload.TryGetProperty("height", out var he) ? he.GetDouble() : DefaultHeight;
                    Dispatcher.Invoke(() => RepositionToAnchor(w, h));
                    break;
                }

                case "window.drag_start":
                    Dispatcher.Invoke(() =>
                    {
                        var hwnd = new WindowInteropHelper(this).Handle;
                        if (hwnd != IntPtr.Zero)
                        {
                            ReleaseCapture();
                            SendMessage(hwnd, WM_NCLBUTTONDOWN, new IntPtr(HT_CAPTION), IntPtr.Zero);
                            _anchorCenterX = Left + Width / 2.0;
                            _anchorTopY = Top;
                        }
                    });
                    break;

                case "window.hide":
                    Dispatcher.Invoke(Hide);
                    break;

                case "ui.command":
                {
                    string text = payload.TryGetProperty("text", out var te) ? te.GetString()?.Trim() ?? "" : "";
                    if (!string.IsNullOrEmpty(text))
                    {
                        SetState("busy", text, "Routing");
                        CommandSubmitted?.Invoke(text);
                    }
                    break;
                }

                case "ui.voice_toggle":
                {
                    string src = payload.TryGetProperty("source", out var se) ? se.GetString() ?? "button" : "button";
                    VoiceToggleRequested?.Invoke(src);
                    break;
                }

                case "user.abort":
                {
                    string src = payload.TryGetProperty("source", out var se) ? se.GetString() ?? "ui_cancel" : "ui_cancel";
                    if (_currentState == "review_sheet" && _activeReviewId is not null)
                    {
                        var rid = _activeReviewId;
                        HideReview(rid);
                        ReviewDecided?.Invoke(rid, false);
                    }
                    else
                    {
                        AbortRequested?.Invoke(src);
                    }
                    break;
                }

                case "ui.next":
                {
                    string action = payload.TryGetProperty("action", out var ae) ? ae.GetString() ?? "" : "";
                    if (_activeReviewId is not null && action is "allow" or "cancel" or "dismiss")
                    {
                        var rid = _activeReviewId;
                        bool approved = action == "allow";
                        HideReview(rid);
                        ReviewDecided?.Invoke(rid, approved);
                    }
                    break;
                }

                case "ui.settings_changed":
                {
                    string? vm = payload.TryGetProperty("voice_mode", out var vme) ? vme.GetString() : null;
                    bool? ret = payload.TryGetProperty("show_reticles", out var re) && re.ValueKind is JsonValueKind.True or JsonValueKind.False ? re.GetBoolean() : null;
                    bool? eg = payload.TryGetProperty("echo_gate", out var ee) && ee.ValueKind is JsonValueKind.True or JsonValueKind.False ? ee.GetBoolean() : null;
                    SettingsChanged?.Invoke(vm, ret, eg);
                    break;
                }

                case "ui.quit":
                    QuitRequested?.Invoke();
                    break;

                case "ui.reindex_apps":
                    ReindexRequested?.Invoke();
                    break;

                case "ui.open_logs":
                    OpenLogsRequested?.Invoke();
                    break;

                case "ui.button_click":
                {
                    string btn = payload.TryGetProperty("button", out var be) ? be.GetString() ?? "" : "";
                    if (!string.IsNullOrEmpty(btn)) ButtonClicked?.Invoke(btn);
                    break;
                }

                case "ui.js_error":
                {
                    JsErrorCount++;
                    string msg = payload.TryGetProperty("message", out var me) ? me.GetString() ?? "" : "";
                    LogWebViewError(msg);
                    break;
                }
            }
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[PillWindow] WebMessage error: {ex.Message}");
        }
    }

    private static void LogWebViewError(string message)
    {
        try
        {
            string logDir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "WinSkydive",
                "logs");
            Directory.CreateDirectory(logDir);
            string line = $"[{DateTime.UtcNow:O}] {message}{Environment.NewLine}";
            File.AppendAllText(Path.Combine(logDir, "webview2_errors.log"), line);
        }
        catch { }
    }

    private void PushToUi(string channel, string? name, object? data)
    {
        var json = JsonSerializer.Serialize(new { channel, name, data });
        var script = $"window.__winSkydiveReceive && window.__winSkydiveReceive({json});";
        Dispatcher.Invoke(() =>
        {
            if (!_webReady || !_uiLoaded || WebView.CoreWebView2 is null)
            {
                if (_pendingScripts.Count < 32)
                    _pendingScripts.Enqueue(script);
                return;
            }
            _ = WebView.CoreWebView2.ExecuteScriptAsync(script);
        });
    }

    private void FlushPendingScripts()
    {
        if (WebView.CoreWebView2 is null) return;
        while (_pendingScripts.Count > 0)
        {
            var script = _pendingScripts.Dequeue();
            _ = WebView.CoreWebView2.ExecuteScriptAsync(script);
        }
    }

    /// <summary>
    /// Lock-free, render-priority coalescing for 30-60 FPS ui.audio_level frames.
    /// Keeps only the latest frame and schedules at most one DispatcherPriority.Render callback.
    /// </summary>
    public void PushAudioLevelJson(string json)
    {
        if (!_webReady || !_uiLoaded) return;
        Interlocked.Exchange(ref _pendingAudioJson, json);
        if (Interlocked.CompareExchange(ref _audioDispatchScheduled, 1, 0) == 0)
        {
            Dispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Render, new Action(() =>
            {
                Interlocked.Exchange(ref _audioDispatchScheduled, 0);
                var latest = Interlocked.Exchange(ref _pendingAudioJson, null);
                if (latest is not null && _webReady && _uiLoaded && WebView.CoreWebView2 is not null)
                {
                    WebView.CoreWebView2.PostWebMessageAsJson(latest);
                }
            }));
        }
    }

    public async Task<JsonElement> InspectUiAsync()
    {
        var op = Dispatcher.InvokeAsync(() =>
        {
            if (!_webReady || !_uiLoaded || WebView.CoreWebView2 is null)
                throw new InvalidOperationException("WebView2 UI is not loaded.");
            return WebView.CoreWebView2.ExecuteScriptAsync(
                "window.__skyInspect ? window.__skyInspect() : { ok: false, error: 'missing_skyisthelimitInspect' }");
        });
        string raw = await (await op.Task.ConfigureAwait(false)).ConfigureAwait(false);
        using var doc = JsonDocument.Parse(string.IsNullOrWhiteSpace(raw) ? "null" : raw);
        return doc.RootElement.Clone();
    }

    public async Task<JsonElement> TestActionAsync(string action, JsonElement? paramsEl)
    {
        if (string.Equals(action, "reload", StringComparison.OrdinalIgnoreCase))
        {
            var tcs = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            var previous = Interlocked.Exchange(ref _reloadTcs, tcs);
            previous?.TrySetCanceled();

            try
            {
                await Dispatcher.InvokeAsync(() =>
                {
                    if (!_webReady || WebView.CoreWebView2 is null)
                        throw new InvalidOperationException("WebView2 is not initialized.");
                    _uiLoaded = false;
                    WebView.CoreWebView2.Reload();
                }).Task.ConfigureAwait(false);

                bool reloaded = await tcs.Task.WaitAsync(TimeSpan.FromSeconds(5)).ConfigureAwait(false);
                return JsonSerializer.SerializeToElement(new { ok = reloaded, reloaded });
            }
            finally
            {
                Interlocked.CompareExchange(ref _reloadTcs, null, tcs);
            }
        }

        string actionLiteral = JsonSerializer.Serialize(action);
        string paramsLiteral = paramsEl is { ValueKind: not JsonValueKind.Undefined and not JsonValueKind.Null } p
            ? p.GetRawText()
            : "null";
        string script =
            $"window.__skyTestAction ? window.__skyTestAction({actionLiteral}, {paramsLiteral}) : {{ ok: false, error: 'missing_skyisthelimitTestAction' }}";

        var op = Dispatcher.InvokeAsync(() =>
        {
            if (!_webReady || !_uiLoaded || WebView.CoreWebView2 is null)
                throw new InvalidOperationException("WebView2 UI is not loaded.");
            return WebView.CoreWebView2.ExecuteScriptAsync(script);
        });
        string raw = await (await op.Task.ConfigureAwait(false)).ConfigureAwait(false);
        using var doc = JsonDocument.Parse(string.IsNullOrWhiteSpace(raw) ? "null" : raw);
        return doc.RootElement.Clone();
    }

    public void ToggleExpand()
    {
        if (!IsVisible) Show();
        Activate();
        PushToUi("ui", "open", new { focus = true });
        PushToUi("ui", "focus", null);
    }

    public void SetState(string state, string? statusText = null, string? gear = null)
    {
        string normalized = string.IsNullOrWhiteSpace(state)
            ? "idle"
            : state.Trim().ToLowerInvariant();
        _currentState = normalized;
        Dispatcher.Invoke(() => _hotkeys?.SetEscapeArmed(
            normalized is "busy" or "thinking" or "review_sheet" or "listening" or "speaking"));

        string uiState = normalized switch
        {
            "collapsed" => "idle",
            "review_sheet" => "review",
            "busy" => "thinking",
            _ => normalized,
        };

        PushToUi("ui", "state", new
        {
            state = uiState,
            status_text = statusText,
            gear,
        });

        if (normalized == "listening" && !string.IsNullOrEmpty(statusText))
            PushToUi("ui", "partial", statusText);
    }

    public void SetVoiceLevel(double rms, string? partialText = null, string? mode = null)
    {
        if (!string.IsNullOrWhiteSpace(mode))
            _voiceMode = mode == "live" ? "live" : "local";

        if (partialText is not null)
            PushToUi("ui", "partial", partialText);
    }

    public void UpdateStatus(
        bool browserConnected,
        bool voiceReady,
        string voiceMode,
        bool liveActive,
        bool showReticles,
        bool echoGate)
    {
        _voiceMode = voiceMode == "live" ? "live" : "local";
        PushToUi("ui", "settings_sync", new
        {
            browser_connected = browserConnected,
            voice_ready = voiceReady,
            voice_mode = _voiceMode,
            live_active = liveActive,
            show_reticles = showReticles,
            echo_gate = echoGate,
            voice = true,
        });
    }

    public void ShowReview(string reviewId, string summary, string? detail = null)
    {
        if (_currentState != "review_sheet")
            _preReviewState = _currentState == "collapsed" ? "idle" : _currentState;
        _activeReviewId = reviewId;
        _currentState = "review_sheet";
        Dispatcher.Invoke(() =>
        {
            _hotkeys?.SetEscapeArmed(true);
            Activate();
        });
        PushToUi("ui", "state", new
        {
            state = "review",
            status_text = summary,
            gear = (string?)null,
        });
        PushToUi("ui", "review", new
        {
            title = summary,
            details = detail ?? "",
            buttons = new object[]
            {
                new { act = "cancel", text = "Cancel" },
                new { act = "allow", text = "Allow once", primary = true },
            },
        });
    }

    public void NotifyAppsReindexed(int count)
    {
        PushToUi("ui", "apps_reindexed", new { count });
    }

    public void HideReview(string? reviewId = null)
    {
        if (reviewId is not null && _activeReviewId is not null && reviewId != _activeReviewId)
            return;
        _activeReviewId = null;
        PushToUi("ui", "review", null);
        if (_currentState == "review_sheet")
        {
            string restore = string.IsNullOrEmpty(_preReviewState) || _preReviewState == "review_sheet"
                ? "idle"
                : _preReviewState;
            _preReviewState = null;
            SetState(restore);
        }
    }
}
