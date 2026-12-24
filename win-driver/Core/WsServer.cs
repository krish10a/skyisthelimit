using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using WinSkydive.WinDriver.Models;
using WinSkydive.WinDriver.UI;

namespace WinSkydive.WinDriver.Core;

public sealed class WsServer : IDisposable
{
    private const string Prefix = "http://127.0.0.1:18789/";

    private readonly HttpListener _listener = new();
    private readonly AppIndexer _indexer;
    private readonly WindowManager _windows;
    private readonly ShellLauncher _launcher;
    private readonly UiaWorker _uia;
    private readonly DxgiCapture _dxgi;
    private readonly OcrWorker _ocr;
    private readonly InputHooks _input;
    private readonly SystemControls _sysControls;
    private readonly PillWindow? _pill;
    private readonly OverlayWindow? _overlay;
    private readonly ConcurrentDictionary<string, WebSocket> _clients = new();
    private readonly CancellationTokenSource _cts = new();
    private readonly JsonSerializerOptions _jsonOpts = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        WriteIndented = false,
    };

    private Task? _acceptLoop;

    public WsServer(
        AppIndexer indexer,
        WindowManager windows,
        ShellLauncher launcher,
        UiaWorker uia,
        DxgiCapture dxgi,
        OcrWorker ocr,
        InputHooks input,
        PillWindow? pill = null,
        OverlayWindow? overlay = null)
    {
        _indexer = indexer;
        _windows = windows;
        _launcher = launcher;
        _uia = uia;
        _dxgi = dxgi;
        _ocr = ocr;
        _input = input;
        _sysControls = new SystemControls(windows);
        _pill = pill;
        _overlay = overlay;
        _listener.Prefixes.Add(Prefix);
    }

    public void Start()
    {
        _listener.Start();
        Console.WriteLine("[WsServer] Listening strictly on ws://127.0.0.1:18789/");
        _acceptLoop = Task.Run(() => AcceptLoopAsync(_cts.Token));
    }

    public async Task BroadcastEventAsync(string eventName, object? data)
    {
        var ev = new RpcEvent { Event = eventName, Data = data };
        var json = JsonSerializer.Serialize(ev, _jsonOpts);
        var bytes = Encoding.UTF8.GetBytes(json);

        foreach (var (id, ws) in _clients)
        {
            if (ws.State != WebSocketState.Open)
            {
                _clients.TryRemove(id, out _);
                continue;
            }
            try
            {
                await ws.SendAsync(new ArraySegment<byte>(bytes), WebSocketMessageType.Text, true, _cts.Token)
                    .ConfigureAwait(false);
            }
            catch
            {
                _clients.TryRemove(id, out _);
            }
        }
    }

    private async Task AcceptLoopAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            HttpListenerContext ctx;
            try
            {
                ctx = await _listener.GetContextAsync().ConfigureAwait(false);
            }
            catch (HttpListenerException) when (ct.IsCancellationRequested)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"[WsServer] Accept error: {ex.Message}");
                continue;
            }

            if (!ctx.Request.IsWebSocketRequest)
            {
                ctx.Response.StatusCode = 400;
                ctx.Response.Close();
                continue;
            }

            var remoteIp = ctx.Request.RemoteEndPoint?.Address;
            if (remoteIp is null || !IPAddress.IsLoopback(remoteIp))
            {
                ctx.Response.StatusCode = 403;
                ctx.Response.Close();
                continue;
            }

            _ = Task.Run(() => HandleClientAsync(ctx, ct), ct);
        }
    }

    private async Task HandleClientAsync(HttpListenerContext ctx, CancellationToken ct)
    {
        WebSocket? ws = null;
        string clientId = Guid.NewGuid().ToString("N");
        try
        {
            var wsCtx = await ctx.AcceptWebSocketAsync(subProtocol: null).ConfigureAwait(false);
            ws = wsCtx.WebSocket;
            _clients[clientId] = ws;
            Console.WriteLine("[WsServer] Client connected");

            await SendJsonAsync(ws, new RpcEvent
            {
                Event = "driver.ready",
                Data = new SystemPingResult
                {
                    Status = "ok",
                    Elevated = ShellLauncher.IsElevated(),
                    DpiMode = "PerMonitorV2",
                    IndexedApps = _indexer.Count,
                }
            }, ct).ConfigureAwait(false);

            var buffer = new byte[64 * 1024];
            var ms = new System.IO.MemoryStream();

            while (ws.State == WebSocketState.Open && !ct.IsCancellationRequested)
            {
                ms.SetLength(0);
                WebSocketReceiveResult result;
                do
                {
                    result = await ws.ReceiveAsync(new ArraySegment<byte>(buffer), ct).ConfigureAwait(false);
                    if (result.MessageType == WebSocketMessageType.Close)
                    {
                        await ws.CloseAsync(WebSocketCloseStatus.NormalClosure, "bye", CancellationToken.None)
                            .ConfigureAwait(false);
                        return;
                    }
                    ms.Write(buffer, 0, result.Count);
                } while (!result.EndOfMessage);

                var raw = Encoding.UTF8.GetString(ms.ToArray());
                var response = await DispatchAsync(raw).ConfigureAwait(false);
                if (response is not null)
                    await SendJsonAsync(ws, response, ct).ConfigureAwait(false);
            }
        }
        catch (OperationCanceledException) { }
        catch (WebSocketException ex)
        {
            Console.WriteLine($"[WsServer] Client disconnected: {ex.Message}");
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[WsServer] Client error: {ex}");
        }
        finally
        {
            _clients.TryRemove(clientId, out _);
            if (_clients.IsEmpty)
                _dxgi.StopStream();
            ws?.Dispose();
        }
    }

    private async Task<RpcResponse?> DispatchAsync(string raw)
    {
        RpcRequest? req;
        try
        {
            req = JsonSerializer.Deserialize<RpcRequest>(raw);
            if (req is null || string.IsNullOrWhiteSpace(req.Method))
                return RpcResponse.Fail(string.Empty, "INVALID_REQUEST: missing method");
        }
        catch (Exception ex)
        {
            return RpcResponse.Fail(string.Empty, $"INVALID_JSON: {ex.Message}");
        }

        // Fast path for 30-60 FPS audio metering: bypass Stopwatch, CurrentTraceId, DriverLogger, and trace.jsonl.
        if (req.Method == "ui.audio_level")
        {
            string json = BuildAudioLevelJson(req.Params);
            _pill?.PushAudioLevelJson(json);
            return string.IsNullOrEmpty(req.Id)
                ? null
                : RpcResponse.Success(req.Id, new { ok = true });
        }

        DriverLogger.CurrentTraceId.Value = string.IsNullOrWhiteSpace(req.TraceId) ? "sys" : req.TraceId;
        var sw = Stopwatch.StartNew();
        try
        {
            object? result = req.Method switch
            {
                // Milestone 1
                "system.ping" => new SystemPingResult
                {
                    Status = "ok",
                    Elevated = ShellLauncher.IsElevated(),
                    DpiMode = "PerMonitorV2",
                    IndexedApps = _indexer.Count,
                },
                "app.list" => new AppListResult
                {
                    Apps = _indexer.GetAll().ToList(),
                    Windows = _windows.ListWindows(),
                },
                "app.reindex" => new { indexed_apps = await _indexer.ReindexAsync().ConfigureAwait(false) },
                "app.launch_or_focus" => await HandleLaunchOrFocusAsync(req.Params).ConfigureAwait(false),
                "app.close" => await HandleAppCloseAsync(req.Params).ConfigureAwait(false),
                "window.list" => _windows.ListWindows(),
                "window.get_foreground" => _windows.GetForeground(),
                "window.focus" => HandleWindowFocus(req.Params),
                "window.close" => await HandleWindowCloseAsync(req.Params).ConfigureAwait(false),

                // Milestone 2: Native UIA3 Worker
                "uia.snapshot" => await HandleUiaSnapshotAsync(req.Params).ConfigureAwait(false),
                "uia.act" => await HandleUiaActAsync(req.Params).ConfigureAwait(false),
                "uia.invoke_ref" => await HandleUiaInvokeRefAsync(req.Params).ConfigureAwait(false),

                // Milestone 2: Optimus-safe DXGI Screen Settle & Capture State
                "screen.wait_settle" => await HandleScreenWaitSettleAsync(req.Params).ConfigureAwait(false),
                "screen.capture_state" => await HandleScreenCaptureStateAsync(req.Params).ConfigureAwait(false),

                // Milestone 2: WPF Floating Pill & Review Sheet
                "ui.set_state" => HandleUiSetState(req.Params),
                "ui.show_review" => HandleUiShowReview(req.Params),
                "ui.hide_review" => HandleUiHideReview(req.Params),
                "ui.inspect" => await HandleUiInspectAsync().ConfigureAwait(false),
                "ui.test_action" => await HandleUiTestActionAsync(req.Params).ConfigureAwait(false),

                // Milestone 3: WinRT OCR (Rung 2.5)
                "ocr.scan" => await HandleOcrScanAsync(req.Params).ConfigureAwait(false),
                "ocr.find_text" => await HandleOcrFindTextAsync(req.Params).ConfigureAwait(false),

                // Milestone 3: DPI-Exact SendInput & Hardware Interrupt Hooks
                "input.set_watch_mode" => HandleInputSetWatchMode(req.Params),
                "input.click_phys" => await HandleInputClickPhysAsync(req.Params).ConfigureAwait(false),
                "input.click_norm" => await HandleInputClickNormAsync(req.Params).ConfigureAwait(false),
                "input.type_text" => HandleInputTypeText(req.Params),
                "input.key_combo" => HandleInputKeyCombo(req.Params),
                "input.scroll" => HandleInputScroll(req.Params),

                // Milestone 3: Multi-Monitor Click-Through Overlay
                "overlay.show_target" => HandleOverlayShowTarget(req.Params),
                "overlay.show_badges" => HandleOverlayShowBadges(req.Params),
                "overlay.annotate" => HandleOverlayAnnotate(req.Params),
                "overlay.edge_glow" => HandleOverlayEdgeGlow(req.Params),
                "overlay.show_review_pointer" => HandleOverlayShowReviewPointer(req.Params),
                "overlay.clear" => HandleOverlayClear(),

                // v3.0.0: State ID Freshness, Frame-Settle, Summon Context, Grace Window
                "state.get" => new { state_id = StateId.Compute(_windows), foreground = _windows.GetForeground() },
                "capture.wait_settled" => await HandleCaptureWaitSettledAsync(req.Params).ConfigureAwait(false),
                "context.summon_snapshot" => HandleContextSummonSnapshot(),
                "input.set_grace_window" => HandleInputSetGraceWindow(req.Params),

                // Milestone 4: Change-Gated Screen Streamer + Voice Waveform + Settings
                "screen.start_stream" => HandleScreenStartStream(req.Params),
                "screen.stop_stream" => HandleScreenStopStream(),
                "ui.set_voice_level" => HandleUiSetVoiceLevel(req.Params),
                "ui.update_status" => HandleUiUpdateStatus(req.Params),

                // Milestone 5: Native Media, Volume & Clipboard (Rung 0)
                "system.media" => HandleSystemMedia(req.Params),
                "system.clipboard_get" => await HandleClipboardGetAsync(req.Params).ConfigureAwait(false),
                "system.clipboard_set" => await HandleClipboardSetAsync(req.Params).ConfigureAwait(false),

                _ => throw new NotSupportedException($"UNKNOWN_METHOD: {req.Method}")
            };

            sw.Stop();
            if (req.Method is not ("system.ping" or "ui.set_voice_level"))
                DriverLogger.Info("rpc.ok", $"{req.Method} ({sw.ElapsedMilliseconds} ms)", new { method = req.Method, elapsed_ms = sw.ElapsedMilliseconds });
            return RpcResponse.Success(req.Id, result);
        }
        catch (Exception ex)
        {
            sw.Stop();
            DriverLogger.Error("rpc.err", $"{req.Method}: {ex.Message}", new { method = req.Method, elapsed_ms = sw.ElapsedMilliseconds, error = ex.Message });
            Console.Error.WriteLine($"[WsServer] method={req.Method} elapsed_ms={sw.ElapsedMilliseconds} error={ex.Message}");
            return RpcResponse.Fail(req.Id, ex.Message);
        }
    }

    private async Task<LaunchResult> HandleLaunchOrFocusAsync(JsonElement? p)
    {
        var query = GetStringParam(p, "query")
            ?? throw new ArgumentException("Missing required param: query");
        return await _launcher.LaunchOrFocusAsync(query).ConfigureAwait(false);
    }

    private async Task<CloseResult> HandleAppCloseAsync(JsonElement? p)
    {
        var query = GetStringParam(p, "query")
            ?? throw new ArgumentException("Missing required param: query");
        bool force = GetBoolParam(p, "force") ?? false;
        bool closeAll = GetBoolParam(p, "close_all") ?? true;
        return await _windows.CloseAppAsync(query, force, closeAll).ConfigureAwait(false);
    }

    private async Task<CloseResult> HandleWindowCloseAsync(JsonElement? p)
    {
        bool force = GetBoolParam(p, "force") ?? false;
        long? hwnd = GetLongParam(p, "hwnd");
        if (hwnd is > 0)
            return await _windows.CloseWindowByHwndAsync(hwnd.Value, force).ConfigureAwait(false);
        return await _windows.CloseAppAsync("active", force, closeAll: false).ConfigureAwait(false);
    }

    private object HandleWindowFocus(JsonElement? p)
    {
        if (p is { ValueKind: JsonValueKind.Object } obj)
        {
            if (obj.TryGetProperty("hwnd", out var hwndEl) && hwndEl.TryGetInt64(out long hwnd))
            {
                bool ok = _windows.FocusWindow(hwnd);
                return new { focused = ok, hwnd };
            }
            if (obj.TryGetProperty("query", out var qEl))
            {
                var q = qEl.GetString();
                if (!string.IsNullOrWhiteSpace(q))
                {
                    var win = _windows.FindMatchingWindow(q)
                        ?? throw new InvalidOperationException($"No open window matched '{q}'.");
                    bool ok = _windows.FocusWindow(win.Hwnd);
                    return new { focused = ok, hwnd = win.Hwnd, title = win.Title, process = win.Process };
                }
            }
        }
        throw new ArgumentException("window.focus requires 'hwnd' or 'query'.");
    }

    private async Task<UiaSnapshotResult> HandleUiaSnapshotAsync(JsonElement? p)
    {
        long? hwnd = GetLongParam(p, "hwnd");
        int maxNodes = GetIntParam(p, "max_nodes") ?? 300;
        int maxControls = GetIntParam(p, "max_controls") ?? 96;
        int timeoutMs = GetIntParam(p, "timeout_ms") ?? 350;
        return await _uia.SnapshotAsync(hwnd, maxNodes, maxControls, timeoutMs).ConfigureAwait(false);
    }

    private async Task<UiaActResult> HandleUiaActAsync(JsonElement? p)
    {
        string snapId = GetStringParam(p, "snapshot_id")
            ?? throw new ArgumentException("Missing required param: snapshot_id");
        int refId = GetIntParam(p, "ref")
            ?? throw new ArgumentException("Missing required param: ref");
        string action = GetStringParam(p, "action")
            ?? throw new ArgumentException("Missing required param: action");
        string? text = GetStringParam(p, "text");
        bool enter = GetBoolParam(p, "enter") ?? false;
        bool allowFocusType = GetBoolParam(p, "allow_focus_type") ?? false;
        return await _uia.ActAsync(snapId, refId, action, text, enter, allowFocusType).ConfigureAwait(false);
    }

    private async Task<ScreenSettleResult> HandleScreenWaitSettleAsync(JsonElement? p)
    {
        int timeoutMs = GetIntParam(p, "timeout_ms") ?? 3000;
        int quietMs = GetIntParam(p, "quiet_ms") ?? 350;
        bool minChange = GetBoolParam(p, "min_change") ?? true;
        return await _dxgi.WaitSettleAsync(timeoutMs, quietMs, minChange).ConfigureAwait(false);
    }

    private async Task<ScreenCaptureStateResult> HandleScreenCaptureStateAsync(JsonElement? p)
    {
        int maxWidth = GetIntParam(p, "max_width") ?? 1280;
        int quality = GetIntParam(p, "quality") ?? 70;
        bool includeImage = GetBoolParam(p, "include_image") ?? false;
        return await _dxgi.CaptureStateAsync(maxWidth, quality, includeImage).ConfigureAwait(false);
    }

    private object HandleUiSetState(JsonElement? p)
    {
        string state = GetStringParam(p, "state") ?? "idle";
        string? statusText = GetStringParam(p, "status_text");
        string? gear = GetStringParam(p, "gear");
        _pill?.SetState(state, statusText, gear);
        return new { state, ui_attached = _pill is not null };
    }

    private object HandleUiShowReview(JsonElement? p)
    {
        string reviewId = GetStringParam(p, "review_id")
            ?? throw new ArgumentException("Missing required param: review_id");
        string summary = GetStringParam(p, "summary")
            ?? throw new ArgumentException("Missing required param: summary");
        string? detail = GetStringParam(p, "detail");
        _pill?.ShowReview(reviewId, summary, detail);
        return new { shown = _pill is not null, review_id = reviewId };
    }

    private object HandleUiHideReview(JsonElement? p)
    {
        string? reviewId = GetStringParam(p, "review_id");
        _pill?.HideReview(reviewId);
        return new { hidden = true };
    }

    private async Task<JsonElement> HandleUiInspectAsync()
    {
        if (_pill is null)
            throw new InvalidOperationException("UI window is not attached (headless mode).");
        return await _pill.InspectUiAsync().ConfigureAwait(false);
    }

    private async Task<JsonElement> HandleUiTestActionAsync(JsonElement? p)
    {
        if (_pill is null)
            throw new InvalidOperationException("UI window is not attached (headless mode).");
        string action = GetStringParam(p, "action")
            ?? throw new ArgumentException("Missing required param: action");
        JsonElement? actionParams = null;
        if (p is { ValueKind: JsonValueKind.Object } obj &&
            obj.TryGetProperty("params", out var paramsEl) &&
            paramsEl.ValueKind is not JsonValueKind.Null and not JsonValueKind.Undefined)
        {
            actionParams = paramsEl;
        }
        return await _pill.TestActionAsync(action, actionParams).ConfigureAwait(false);
    }

    private static string BuildAudioLevelJson(JsonElement? p)
    {
        var buffer = new System.Buffers.ArrayBufferWriter<byte>(256);
        using (var writer = new Utf8JsonWriter(buffer))
        {
            writer.WriteStartObject();
            writer.WriteString("type", "ui.audio_level");
            if (p is { ValueKind: JsonValueKind.Object } obj)
            {
                foreach (var prop in obj.EnumerateObject())
                {
                    if (string.Equals(prop.Name, "type", StringComparison.Ordinal))
                        continue;
                    prop.WriteTo(writer);
                }
            }
            writer.WriteEndObject();
        }
        return Encoding.UTF8.GetString(buffer.WrittenSpan);
    }

    private async Task<OcrScanResult> HandleOcrScanAsync(JsonElement? p)
    {
        long? hwnd = GetLongParam(p, "hwnd");
        return await _ocr.ScanAsync(hwnd).ConfigureAwait(false);
    }

    private async Task<OcrFindTextResult> HandleOcrFindTextAsync(JsonElement? p)
    {
        string query = GetStringParam(p, "query")
            ?? throw new ArgumentException("Missing required param: query");
        long? hwnd = GetLongParam(p, "hwnd");
        bool exact = GetBoolParam(p, "exact") ?? false;
        return await _ocr.FindTextAsync(query, hwnd, exact).ConfigureAwait(false);
    }

    private object HandleInputSetWatchMode(JsonElement? p)
    {
        bool enabled = GetBoolParam(p, "enabled") ?? false;
        _input.SetWatchMode(enabled);
        return new { watch_mode = _input.IsWatchMode };
    }

    private async Task<InputActionResult> HandleInputClickPhysAsync(JsonElement? p)
    {
        int x = GetIntParam(p, "x") ?? throw new ArgumentException("Missing required param: x");
        int y = GetIntParam(p, "y") ?? throw new ArgumentException("Missing required param: y");
        string button = GetStringParam(p, "button") ?? "left";
        long? expectedHwnd = GetLongParam(p, "expected_hwnd");
        bool showReticle = GetBoolParam(p, "show_reticle") ?? true;

        if (showReticle && _overlay is not null)
        {
            _overlay.ShowTarget(x, y);
            await Task.Delay(150).ConfigureAwait(false);
        }
        return _input.ClickPhysical(x, y, button, expectedHwnd);
    }

    private async Task<InputActionResult> HandleInputClickNormAsync(JsonElement? p)
    {
        double nx = GetDoubleParam(p, "x") ?? throw new ArgumentException("Missing required param: x");
        double ny = GetDoubleParam(p, "y") ?? throw new ArgumentException("Missing required param: y");
        string button = GetStringParam(p, "button") ?? "left";
        long? expectedHwnd = GetLongParam(p, "expected_hwnd");
        bool showReticle = GetBoolParam(p, "show_reticle") ?? true;

        CaptureRect rect = ParseCaptureRect(p) ?? _dxgi.GetPrimaryCaptureRect();
        var (px, py) = InputHooks.NormalizedToPhysical(nx, ny, rect);

        if (showReticle && _overlay is not null)
        {
            _overlay.ShowTarget(px, py);
            await Task.Delay(150).ConfigureAwait(false);
        }
        return _input.ClickPhysical(px, py, button, expectedHwnd);
    }

    private InputActionResult HandleInputTypeText(JsonElement? p)
    {
        string text = GetStringParam(p, "text") ?? throw new ArgumentException("Missing required param: text");
        bool enter = GetBoolParam(p, "enter") ?? false;
        long? expectedHwnd = GetLongParam(p, "expected_hwnd");
        return _input.TypeUnicodeText(text, enter, expectedHwnd);
    }

    private InputActionResult HandleInputKeyCombo(JsonElement? p)
    {
        var keys = new List<string>();
        if (p is { ValueKind: JsonValueKind.Object } obj &&
            obj.TryGetProperty("keys", out var arr) &&
            arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in arr.EnumerateArray())
            {
                var s = item.GetString();
                if (!string.IsNullOrWhiteSpace(s)) keys.Add(s);
            }
        }
        return _input.SendKeyCombo(keys);
    }

    private InputActionResult HandleInputScroll(JsonElement? p)
    {
        int delta = GetIntParam(p, "delta") ?? throw new ArgumentException("Missing required param: delta");
        int? x = GetIntParam(p, "x");
        int? y = GetIntParam(p, "y");
        return _input.Scroll(delta, x, y);
    }

    private object HandleOverlayShowTarget(JsonElement? p)
    {
        int x = GetIntParam(p, "x") ?? throw new ArgumentException("Missing required param: x");
        int y = GetIntParam(p, "y") ?? throw new ArgumentException("Missing required param: y");
        string? label = GetStringParam(p, "label");
        if (_overlay is null) return new { ok = true, headless = true };
        _overlay.ShowTarget(x, y, label);
        return new { ok = true, headless = false, x, y };
    }

    private object HandleOverlayShowBadges(JsonElement? p)
    {
        if (_overlay is null) return new { ok = true, headless = true };
        var list = new List<OverlayBadgeItem>();
        if (p is { ValueKind: JsonValueKind.Object } obj &&
            obj.TryGetProperty("badges", out var arr) &&
            arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in arr.EnumerateArray())
            {
                var label = el.TryGetProperty("label", out var l) ? l.GetString() ?? "" : "";
                int x = el.TryGetProperty("x", out var xe) && xe.TryGetInt32(out int xv) ? xv : 0;
                int y = el.TryGetProperty("y", out var ye) && ye.TryGetInt32(out int yv) ? yv : 0;
                list.Add(new OverlayBadgeItem { Label = label, X = x, Y = y });
            }
        }
        _overlay.ShowBadges(list);
        return new { ok = true, headless = false, count = list.Count };
    }

    private object HandleOverlayClear()
    {
        if (_overlay is null) return new { ok = true, headless = true };
        _overlay.ClearOverlay();
        return new { ok = true, headless = false };
    }

    private object HandleOverlayAnnotate(JsonElement? p)
    {
        if (_overlay is null) return new { ok = true, headless = true, count = 0 };
        if (p is { ValueKind: JsonValueKind.Object } obj && obj.TryGetProperty("annotations", out var arr))
        {
            _overlay.Annotate(arr);
            return new { ok = true, count = arr.ValueKind == JsonValueKind.Array ? arr.GetArrayLength() : 0 };
        }
        return new { ok = true, count = 0 };
    }

    private object HandleOverlayEdgeGlow(JsonElement? p)
    {
        bool active = GetBoolParam(p, "active") ?? false;
        _overlay?.SetEdgeGlow(active);
        return new { ok = true, active };
    }

    private object HandleOverlayShowReviewPointer(JsonElement? p)
    {
        int x = GetIntParam(p, "x") ?? 0;
        int y = GetIntParam(p, "y") ?? 0;
        string? label = GetStringParam(p, "label");
        _overlay?.ShowReviewPointer(x, y, label);
        return new { ok = true, shown = _overlay is not null, x, y };
    }

    private async Task<object> HandleCaptureWaitSettledAsync(JsonElement? p)
    {
        int timeoutMs = GetIntParam(p, "timeout_ms") ?? 1800;
        int sampleMs = GetIntParam(p, "sample_ms") ?? 80;
        int stableFrames = GetIntParam(p, "stable_frames") ?? 2;
        int quietMs = Math.Max(100, sampleMs * stableFrames);
        var res = await _dxgi.WaitSettleAsync(timeoutMs, quietMs, minChange: false).ConfigureAwait(false);
        return new
        {
            settled = true,
            changed = res.Changed,
            frames_seen = res.FramesSeen,
            elapsed_ms = res.ElapsedMs,
            backend = res.Backend,
            state_id = StateId.Compute(_windows),
        };
    }

    private object HandleContextSummonSnapshot()
    {
        var fg = _windows.GetForeground();
        string sid = StateId.Compute(_windows);
        bool blocked = PrivacyGuard.IsBlocked(fg?.Process, fg?.Title);
        return new
        {
            ok = true,
            hwnd = fg?.Hwnd ?? 0,
            process = fg?.Process ?? "",
            title = fg?.Title ?? "",
            state_id = sid,
            redacted = blocked,
            selected_text = blocked ? null : "",
        };
    }

    private object? CheckExpectedStateId(JsonElement? p)
    {
        string? expected = GetStringParam(p, "expected_state_id");
        if (string.IsNullOrWhiteSpace(expected)) return null;
        string actual = StateId.Compute(_windows);
        if (!string.Equals(expected, actual, StringComparison.OrdinalIgnoreCase))
        {
            return new
            {
                ok = false,
                error = "STALE_STATE",
                expected_state_id = expected,
                actual_state_id = actual,
                foreground = _windows.GetForeground(),
            };
        }
        return null;
    }

    private async Task<object> HandleUiaInvokeRefAsync(JsonElement? p)
    {
        var stale = CheckExpectedStateId(p);
        if (stale is not null) return stale;

        string snapId = GetStringParam(p, "snapshot_id") ?? GetStringParam(p, "state_id") ?? "";
        int refId = GetIntParam(p, "ref_id") ?? GetIntParam(p, "ref")
            ?? throw new ArgumentException("Missing required param: ref_id");
        string action = GetStringParam(p, "action") ?? "invoke";
        string? value = GetStringParam(p, "value") ?? GetStringParam(p, "text");
        bool enter = GetBoolParam(p, "enter") ?? false;
        bool allowFocus = GetBoolParam(p, "allow_focus_type") ?? false;
        return await _uia.ActAsync(snapId, refId, action, value, enter, allowFocus).ConfigureAwait(false);
    }

    private object HandleInputSetGraceWindow(JsonElement? p)
    {
        int ms = GetIntParam(p, "duration_ms") ?? 1000;
        _input.SetGraceWindow(ms);
        return new { ok = true, duration_ms = ms };
    }

    private object HandleScreenStartStream(JsonElement? p)
    {
        double maxFps = GetDoubleParam(p, "max_fps") ?? 1.0;
        int maxWidth = GetIntParam(p, "max_width") ?? 1024;
        int quality = GetIntParam(p, "quality") ?? 65;
        _dxgi.StartStream(maxFps, maxWidth, quality);
        return new { streaming = true, max_fps = maxFps, max_width = maxWidth, quality };
    }

    private object HandleScreenStopStream()
    {
        _dxgi.StopStream();
        return new { streaming = false };
    }

    private object HandleUiSetVoiceLevel(JsonElement? p)
    {
        double rms = GetDoubleParam(p, "rms") ?? 0.0;
        string? partialText = GetStringParam(p, "partial_text");
        string? mode = GetStringParam(p, "mode");
        _pill?.SetVoiceLevel(rms, partialText, mode);
        return new { ok = true, ui_attached = _pill is not null };
    }

    private object HandleUiUpdateStatus(JsonElement? p)
    {
        bool browserConnected = GetBoolParam(p, "browser_connected") ?? false;
        bool voiceReady = GetBoolParam(p, "voice_ready") ?? false;
        string voiceMode = GetStringParam(p, "voice_mode") ?? "local";
        bool liveActive = GetBoolParam(p, "live_active") ?? false;
        bool showReticles = GetBoolParam(p, "show_reticles") ?? true;
        bool echoGate = GetBoolParam(p, "echo_gate") ?? true;
        _pill?.UpdateStatus(browserConnected, voiceReady, voiceMode, liveActive, showReticles, echoGate);
        return new { ok = true, ui_attached = _pill is not null };
    }

    private object HandleSystemMedia(JsonElement? p)
    {
        string action = GetStringParam(p, "action")
            ?? throw new ArgumentException("Missing required param: action");
        int steps = GetIntParam(p, "steps") ?? 1;
        return _sysControls.Media(action, steps);
    }

    private async Task<object> HandleClipboardGetAsync(JsonElement? p)
    {
        int maxChars = GetIntParam(p, "max_chars") ?? 4000;
        return await _sysControls.ClipboardGetAsync(maxChars).ConfigureAwait(false);
    }

    private async Task<object> HandleClipboardSetAsync(JsonElement? p)
    {
        string text = GetStringParam(p, "text") ?? string.Empty;
        return await _sysControls.ClipboardSetAsync(text).ConfigureAwait(false);
    }

    private static CaptureRect? ParseCaptureRect(JsonElement? p)
    {
        if (p is { ValueKind: JsonValueKind.Object } obj &&
            obj.TryGetProperty("capture_rect", out var r) &&
            r.ValueKind == JsonValueKind.Object)
        {
            int left = r.TryGetProperty("left", out var l) && l.TryGetInt32(out int lv) ? lv : 0;
            int top = r.TryGetProperty("top", out var t) && t.TryGetInt32(out int tv) ? tv : 0;
            int width = r.TryGetProperty("width", out var w) && w.TryGetInt32(out int wv) ? wv : 0;
            int height = r.TryGetProperty("height", out var h) && h.TryGetInt32(out int hv) ? hv : 0;
            if (width > 0 && height > 0)
                return new CaptureRect { Left = left, Top = top, Width = width, Height = height };
        }
        return null;
    }

    private static double? GetDoubleParam(JsonElement? p, string key) =>
        p is { ValueKind: JsonValueKind.Object } obj && obj.TryGetProperty(key, out var val) && val.TryGetDouble(out double v)
            ? v
            : null;

    private static string? GetStringParam(JsonElement? p, string key) =>
        p is { ValueKind: JsonValueKind.Object } obj && obj.TryGetProperty(key, out var val) && val.ValueKind == JsonValueKind.String
            ? val.GetString()
            : null;

    private static int? GetIntParam(JsonElement? p, string key) =>
        p is { ValueKind: JsonValueKind.Object } obj && obj.TryGetProperty(key, out var val) && val.TryGetInt32(out int v)
            ? v
            : null;

    private static long? GetLongParam(JsonElement? p, string key) =>
        p is { ValueKind: JsonValueKind.Object } obj && obj.TryGetProperty(key, out var val) && val.TryGetInt64(out long v)
            ? v
            : null;

    private static bool? GetBoolParam(JsonElement? p, string key) =>
        p is { ValueKind: JsonValueKind.Object } obj && obj.TryGetProperty(key, out var val) &&
        (val.ValueKind == JsonValueKind.True || val.ValueKind == JsonValueKind.False)
            ? val.GetBoolean()
            : null;

    private async Task SendJsonAsync<T>(WebSocket ws, T payload, CancellationToken ct)
    {
        var json = JsonSerializer.Serialize(payload, _jsonOpts);
        var bytes = Encoding.UTF8.GetBytes(json);
        await ws.SendAsync(new ArraySegment<byte>(bytes), WebSocketMessageType.Text, true, ct)
            .ConfigureAwait(false);
    }

    public void Dispose()
    {
        _cts.Cancel();
        try { _listener.Stop(); } catch { }
        try { _listener.Close(); } catch { }
        try { _acceptLoop?.Wait(1000); } catch { }
        _cts.Dispose();
    }
}
