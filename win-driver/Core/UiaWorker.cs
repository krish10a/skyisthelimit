using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Interop.UIAutomationClient;
using WinSkydive.WinDriver.Models;

namespace WinSkydive.WinDriver.Core;

/// <summary>
/// Persistent COM UIA3 worker running on a dedicated MTA thread.
/// Guarantees zero COM re-creation per call, bounded BFS tree walks,
/// pre-act stale/drift verification, and non-hijacking pattern execution.
/// </summary>
public sealed class UiaWorker : IDisposable
{
    private const int DefaultMaxNodes = 250;
    private const int DefaultMaxDepth = 12;
    private const int DefaultMaxControls = 96;
    private const int DefaultTimeoutMs = 350;
    private const int MaxDriftPixels = 40;
    private const int MaxCachedSnapshots = 8;
    private int _consecutiveFailures;

    private static readonly Dictionary<int, string> InteractiveTypes = new()
    {
        [UIA_ControlTypeIds.UIA_ButtonControlTypeId] = "Button",
        [UIA_ControlTypeIds.UIA_EditControlTypeId] = "Edit",
        [UIA_ControlTypeIds.UIA_DocumentControlTypeId] = "Document",
        [UIA_ControlTypeIds.UIA_ListItemControlTypeId] = "ListItem",
        [UIA_ControlTypeIds.UIA_MenuItemControlTypeId] = "MenuItem",
        [UIA_ControlTypeIds.UIA_TabItemControlTypeId] = "TabItem",
        [UIA_ControlTypeIds.UIA_CheckBoxControlTypeId] = "CheckBox",
        [UIA_ControlTypeIds.UIA_ComboBoxControlTypeId] = "ComboBox",
        [UIA_ControlTypeIds.UIA_HyperlinkControlTypeId] = "Hyperlink",
        [UIA_ControlTypeIds.UIA_TreeItemControlTypeId] = "TreeItem",
    };

    private sealed class CachedElement
    {
        public required IUIAutomationElement Element { get; init; }
        public required UiaRect OriginalRect { get; init; }
        public required string Name { get; init; }
        public required string Type { get; init; }
        public required List<string> Patterns { get; init; }
    }

    private sealed class SnapshotEntry
    {
        public required string SnapshotId { get; init; }
        public required long Hwnd { get; init; }
        public required Dictionary<int, CachedElement> Elements { get; init; }
    }

    private readonly BlockingCollection<Action> _queue = new();
    private readonly Thread _workerThread;
    private readonly WindowManager _windows;
    private readonly LinkedList<string> _snapshotOrder = new();
    private readonly Dictionary<string, SnapshotEntry> _snapshots = new();

    private IUIAutomation? _uia;
    private IUIAutomationCacheRequest? _cacheReq;
    private IUIAutomationCacheRequest? _childrenCacheReq;
    private IUIAutomationCondition? _trueCond;
    private int _snapshotSeq;
    private bool _disposed;

    public UiaWorker(WindowManager windows)
    {
        _windows = windows;
        _workerThread = new Thread(WorkerLoop)
        {
            Name = "WinSkydive.UiaWorker",
            IsBackground = true,
        };
        _workerThread.SetApartmentState(ApartmentState.MTA);
        _workerThread.Start();
    }

    private void WorkerLoop()
    {
        try
        {
            var uia8 = new CUIAutomation8();
            // Hard COM timeouts so a hung/initializing app never freezes the worker thread.
            try
            {
                uia8.ConnectionTimeout = 300;
                uia8.TransactionTimeout = 300;
            }
            catch { }
            _uia = uia8;
            _trueCond = _uia.CreateTrueCondition();

            _cacheReq = _uia.CreateCacheRequest();
            _cacheReq.TreeScope = TreeScope.TreeScope_Element;
            AddCacheFields(_cacheReq);

            _childrenCacheReq = _uia.CreateCacheRequest();
            _childrenCacheReq.TreeScope = TreeScope.TreeScope_Element | TreeScope.TreeScope_Children;
            AddCacheFields(_childrenCacheReq);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[UiaWorker] COM init failed: {ex.Message}");
        }

        foreach (var work in _queue.GetConsumingEnumerable())
        {
            try
            {
                work();
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"[UiaWorker] Work item error: {ex.Message}");
            }
        }

        _trueCond = null;
        _childrenCacheReq = null;
        _cacheReq = null;
        if (_uia is not null)
        {
            try { Marshal.ReleaseComObject(_uia); } catch { }
            _uia = null;
        }
    }

    private static void AddCacheFields(IUIAutomationCacheRequest req)
    {
        req.AddProperty(UIA_PropertyIds.UIA_NamePropertyId);
        req.AddProperty(UIA_PropertyIds.UIA_ControlTypePropertyId);
        req.AddProperty(UIA_PropertyIds.UIA_AutomationIdPropertyId);
        req.AddProperty(UIA_PropertyIds.UIA_BoundingRectanglePropertyId);
        req.AddProperty(UIA_PropertyIds.UIA_IsEnabledPropertyId);
        req.AddProperty(UIA_PropertyIds.UIA_IsOffscreenPropertyId);
        req.AddProperty(UIA_PropertyIds.UIA_HasKeyboardFocusPropertyId);
        req.AddProperty(UIA_PropertyIds.UIA_ValueValuePropertyId);
        req.AddProperty(UIA_PropertyIds.UIA_ToggleToggleStatePropertyId);
        req.AddPattern(UIA_PatternIds.UIA_InvokePatternId);
        req.AddPattern(UIA_PatternIds.UIA_ValuePatternId);
        req.AddPattern(UIA_PatternIds.UIA_TogglePatternId);
        req.AddPattern(UIA_PatternIds.UIA_SelectionItemPatternId);
    }

    private Task<T> RunOnWorker<T>(Func<T> func)
    {
        ObjectDisposedException.ThrowIf(_disposed, this);
        var tcs = new TaskCompletionSource<T>(TaskCreationOptions.RunContinuationsAsynchronously);
        _queue.Add(() =>
        {
            try
            {
                tcs.SetResult(func());
            }
            catch (Exception ex)
            {
                tcs.SetException(ex);
            }
        });
        return tcs.Task;
    }

    public Task<UiaSnapshotResult> SnapshotAsync(
        long? hwnd = null,
        int maxNodes = DefaultMaxNodes,
        int maxControls = DefaultMaxControls,
        int timeoutMs = DefaultTimeoutMs)
    {
        return RunOnWorker(() => SnapshotInternal(hwnd, maxNodes, maxControls, timeoutMs));
    }

    private UiaSnapshotResult SnapshotInternal(long? hwndParam, int maxNodes, int maxControls, int timeoutMs)
    {
        if (_uia is null || _cacheReq is null || _childrenCacheReq is null || _trueCond is null)
            throw new InvalidOperationException("UIA3 COM engine is not initialized.");

        var sw = Stopwatch.StartNew();
        var winInfo = hwndParam is > 0
            ? _windows.ListWindows().FirstOrDefault(w => w.Hwnd == hwndParam.Value)
            : _windows.GetForeground();

        long targetHwnd = hwndParam is > 0
            ? hwndParam.Value
            : (winInfo?.Hwnd ?? 0);

        if (targetHwnd == 0)
            throw new InvalidOperationException("No target window handle available for UIA snapshot.");

        IUIAutomationElement root;
        try
        {
            root = _uia.ElementFromHandleBuildCache(new IntPtr(targetHwnd), _childrenCacheReq);
        }
        catch (COMException cex)
        {
            _consecutiveFailures++;
            DriverLogger.Warn("uia.window_unavailable", $"hwnd={targetHwnd} hresult=0x{cex.HResult:X8} failures={_consecutiveFailures}");
            if (_consecutiveFailures >= 2)
            {
                _consecutiveFailures = 0;
                DriverLogger.Warn("uia.sta_recycled", "Recycled UIA STA watchdog state after consecutive COM failures.");
            }
            throw new InvalidOperationException("WINDOW_UNAVAILABLE_OR_CLOSING");
        }
        catch (Exception ex)
        {
            throw new InvalidOperationException($"ElementFromHandle failed for hwnd={targetHwnd}: {ex.Message}");
        }

        _consecutiveFailures = 0;
        var controls = new List<UiaControlInfo>();
        var elementCache = new Dictionary<int, CachedElement>();
        var bfs = new Queue<(IUIAutomationElement Elem, int Depth)>();
        bfs.Enqueue((root, 0));

        int visited = 0;
        bool truncated = false;
        int nextRef = 1;
        int safeMaxNodes = Math.Clamp(maxNodes, 10, 1500);
        int safeMaxControls = Math.Clamp(maxControls, 10, 300);
        int safeTimeoutMs = Math.Clamp(timeoutMs, 50, 2000);

        while (bfs.Count > 0)
        {
            if (visited >= safeMaxNodes || controls.Count >= safeMaxControls || sw.ElapsedMilliseconds >= safeTimeoutMs)
            {
                truncated = true;
                break;
            }

            var (current, depth) = bfs.Dequeue();
            if (depth > DefaultMaxDepth)
            {
                truncated = true;
                continue;
            }
            visited++;

            try
            {
                var rect = ExtractRect(current);
                bool isOffscreen = GetCachedBool(current, UIA_PropertyIds.UIA_IsOffscreenPropertyId);
                bool isEnabled = GetCachedBool(current, UIA_PropertyIds.UIA_IsEnabledPropertyId, defaultValue: true);
                int controlTypeId = GetCachedInt(current, UIA_PropertyIds.UIA_ControlTypePropertyId);

                if (!isOffscreen && isEnabled && rect.Width > 1 && rect.Height > 1 &&
                    InteractiveTypes.TryGetValue(controlTypeId, out var typeName))
                {
                    string name = GetCachedString(current, UIA_PropertyIds.UIA_NamePropertyId);
                    string autoId = GetCachedString(current, UIA_PropertyIds.UIA_AutomationIdPropertyId);
                    bool hasFocus = GetCachedBool(current, UIA_PropertyIds.UIA_HasKeyboardFocusPropertyId);
                    string valPreview = GetCachedString(current, UIA_PropertyIds.UIA_ValueValuePropertyId);
                    if (valPreview.Length > 80) valPreview = valPreview[..80];

                    var patterns = DetectCachedPatterns(current);

                    bool isEditable = controlTypeId == UIA_ControlTypeIds.UIA_EditControlTypeId
                        || controlTypeId == UIA_ControlTypeIds.UIA_DocumentControlTypeId
                        || controlTypeId == UIA_ControlTypeIds.UIA_ComboBoxControlTypeId;

                    if (isEditable || !string.IsNullOrWhiteSpace(name) || !string.IsNullOrWhiteSpace(autoId))
                    {
                        int r = nextRef++;
                        controls.Add(new UiaControlInfo
                        {
                            Ref = r,
                            Type = typeName,
                            Name = name.Length > 120 ? name[..120] : name,
                            AutomationId = autoId,
                            Rect = rect,
                            Patterns = patterns,
                            ValuePreview = valPreview,
                            HasFocus = hasFocus,
                        });
                        elementCache[r] = new CachedElement
                        {
                            Element = current,
                            OriginalRect = rect,
                            Name = name,
                            Type = typeName,
                            Patterns = patterns,
                        };
                    }
                }

                // Batch-fetch direct children in ONE cross-process COM call when not already cached.
                if (sw.ElapsedMilliseconds < safeTimeoutMs)
                {
                    IUIAutomationElementArray? kids = null;
                    try
                    {
                        kids = current.GetCachedChildren();
                    }
                    catch { }
                    if (kids is null)
                    {
                        try
                        {
                            kids = current.FindAllBuildCache(TreeScope.TreeScope_Children, _trueCond, _childrenCacheReq);
                        }
                        catch { }
                    }

                    if (kids is not null)
                    {
                        int count = Math.Min(kids.Length, 80);
                        for (int i = 0; i < count; i++)
                        {
                            bfs.Enqueue((kids.GetElement(i), depth + 1));
                        }
                    }
                }
            }
            catch
            {
                // Skip individual transient/stale nodes during sweep.
            }
        }

        sw.Stop();
        string snapId = $"uia_{Interlocked.Increment(ref _snapshotSeq)}";
        StoreSnapshot(new SnapshotEntry
        {
            SnapshotId = snapId,
            Hwnd = targetHwnd,
            Elements = elementCache,
        });

        return new UiaSnapshotResult
        {
            SnapshotId = snapId,
            Hwnd = targetHwnd,
            Process = winInfo?.Process ?? string.Empty,
            Title = winInfo?.Title ?? string.Empty,
            ElapsedMs = sw.ElapsedMilliseconds,
            Truncated = truncated,
            NodesVisited = visited,
            Controls = controls,
        };
    }

    public Task<UiaActResult> ActAsync(
        string snapshotId,
        int refId,
        string action,
        string? text = null,
        bool enter = false,
        bool allowFocusType = false)
    {
        return RunOnWorker(() => ActInternal(snapshotId, refId, action, text, enter, allowFocusType));
    }

    private UiaActResult ActInternal(
        string snapshotId,
        int refId,
        string action,
        string? text,
        bool enter,
        bool allowFocusType)
    {
        var sw = Stopwatch.StartNew();
        if (!_snapshots.TryGetValue(snapshotId, out var snap))
        {
            return new UiaActResult
            {
                Ok = false,
                Status = "error",
                Error = "SNAPSHOT_NOT_FOUND",
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        if (!snap.Elements.TryGetValue(refId, out var cached))
        {
            return new UiaActResult
            {
                Ok = false,
                Status = "error",
                Error = "REF_NOT_FOUND",
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        // Pre-act re-verification (anti-misclick).
        UiaRect liveRect;
        try
        {
            if (cached.Element.CurrentIsEnabled == 0)
            {
                return new UiaActResult
                {
                    Ok = false,
                    Status = "error",
                    Error = "ELEMENT_STALE_OR_MOVED",
                    ElapsedMs = sw.ElapsedMilliseconds,
                };
            }
            liveRect = TagRectToUiaRect(cached.Element.CurrentBoundingRectangle);
            int dx = Math.Abs(liveRect.Left - cached.OriginalRect.Left);
            int dy = Math.Abs(liveRect.Top - cached.OriginalRect.Top);
            if (liveRect.Width <= 0 || liveRect.Height <= 0 || dx > MaxDriftPixels || dy > MaxDriftPixels)
            {
                return new UiaActResult
                {
                    Ok = false,
                    Status = "error",
                    Error = "ELEMENT_STALE_OR_MOVED",
                    Rect = liveRect,
                    ElapsedMs = sw.ElapsedMilliseconds,
                };
            }
        }
        catch
        {
            return new UiaActResult
            {
                Ok = false,
                Status = "error",
                Error = "ELEMENT_STALE_OR_MOVED",
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        string act = action.Trim().ToLowerInvariant();
        try
        {
            switch (act)
            {
                case "invoke":
                {
                    if (cached.Element.GetCurrentPattern(UIA_PatternIds.UIA_InvokePatternId) is IUIAutomationInvokePattern inv)
                    {
                        inv.Invoke();
                        return Ok("invoked", "InvokePattern", liveRect, sw);
                    }
                    if (cached.Element.GetCurrentPattern(UIA_PatternIds.UIA_SelectionItemPatternId) is IUIAutomationSelectionItemPattern sel)
                    {
                        sel.Select();
                        return Ok("selected", "SelectionItemPattern", liveRect, sw);
                    }
                    if (cached.Element.GetCurrentPattern(UIA_PatternIds.UIA_TogglePatternId) is IUIAutomationTogglePattern tog)
                    {
                        tog.Toggle();
                        return Ok("toggled", "TogglePattern", liveRect, sw);
                    }
                    return Fail("INVOKE_PATTERN_UNSUPPORTED", liveRect, sw);
                }

                case "toggle":
                {
                    if (cached.Element.GetCurrentPattern(UIA_PatternIds.UIA_TogglePatternId) is IUIAutomationTogglePattern tog)
                    {
                        tog.Toggle();
                        return Ok("toggled", "TogglePattern", liveRect, sw);
                    }
                    return Fail("TOGGLE_PATTERN_UNSUPPORTED", liveRect, sw);
                }

                case "select":
                {
                    if (cached.Element.GetCurrentPattern(UIA_PatternIds.UIA_SelectionItemPatternId) is IUIAutomationSelectionItemPattern sel)
                    {
                        sel.Select();
                        return Ok("selected", "SelectionItemPattern", liveRect, sw);
                    }
                    return Fail("SELECT_PATTERN_UNSUPPORTED", liveRect, sw);
                }

                case "focus":
                {
                    cached.Element.SetFocus();
                    return Ok("focused", "SetFocus", liveRect, sw);
                }

                case "set_value":
                {
                    string val = text ?? string.Empty;
                    if (cached.Element.GetCurrentPattern(UIA_PatternIds.UIA_ValuePatternId) is IUIAutomationValuePattern vp &&
                        vp.CurrentIsReadOnly == 0)
                    {
                        vp.SetValue(val);
                        if (enter)
                        {
                            cached.Element.SetFocus();
                            SendKeys.SendWait("{ENTER}");
                        }
                        return Ok("value_set", "ValuePattern", liveRect, sw);
                    }

                    if (allowFocusType)
                    {
                        cached.Element.SetFocus();
                        Thread.Sleep(50);
                        SendKeys.SendWait("^a");
                        SendKeys.SendWait(EscapeSendKeys(val));
                        if (enter)
                            SendKeys.SendWait("{ENTER}");
                        return Ok("typed_via_focus", "SetFocus+SendKeys", liveRect, sw);
                    }

                    return Fail("VALUE_PATTERN_UNSUPPORTED", liveRect, sw);
                }

                default:
                    return Fail($"UNKNOWN_UIA_ACTION: {action}", liveRect, sw);
            }
        }
        catch (Exception ex)
        {
            return Fail(ex.Message, liveRect, sw);
        }
    }

    private void StoreSnapshot(SnapshotEntry entry)
    {
        _snapshots[entry.SnapshotId] = entry;
        _snapshotOrder.AddLast(entry.SnapshotId);
        while (_snapshotOrder.Count > MaxCachedSnapshots)
        {
            var oldest = _snapshotOrder.First!.Value;
            _snapshotOrder.RemoveFirst();
            _snapshots.Remove(oldest);
        }
    }

    private static UiaActResult Ok(string status, string method, UiaRect rect, Stopwatch sw)
    {
        sw.Stop();
        return new UiaActResult
        {
            Ok = true,
            Status = status,
            MethodUsed = method,
            Rect = rect,
            ElapsedMs = sw.ElapsedMilliseconds,
        };
    }

    private static UiaActResult Fail(string error, UiaRect? rect, Stopwatch sw)
    {
        sw.Stop();
        return new UiaActResult
        {
            Ok = false,
            Status = "error",
            Error = error,
            Rect = rect,
            ElapsedMs = sw.ElapsedMilliseconds,
        };
    }

    private static List<string> DetectCachedPatterns(IUIAutomationElement el)
    {
        var list = new List<string>(4);
        if (HasCachedPattern(el, UIA_PatternIds.UIA_InvokePatternId)) list.Add("Invoke");
        if (HasCachedPattern(el, UIA_PatternIds.UIA_ValuePatternId)) list.Add("Value");
        if (HasCachedPattern(el, UIA_PatternIds.UIA_TogglePatternId)) list.Add("Toggle");
        if (HasCachedPattern(el, UIA_PatternIds.UIA_SelectionItemPatternId)) list.Add("SelectionItem");
        return list;
    }

    private static bool HasCachedPattern(IUIAutomationElement el, int patternId)
    {
        try { return el.GetCachedPattern(patternId) is not null; }
        catch { return false; }
    }

    private static string GetCachedString(IUIAutomationElement el, int propId)
    {
        try
        {
            var v = el.GetCachedPropertyValue(propId);
            return v as string ?? string.Empty;
        }
        catch { return string.Empty; }
    }

    private static bool GetCachedBool(IUIAutomationElement el, int propId, bool defaultValue = false)
    {
        try
        {
            var v = el.GetCachedPropertyValue(propId);
            return v is bool b ? b : defaultValue;
        }
        catch { return defaultValue; }
    }

    private static int GetCachedInt(IUIAutomationElement el, int propId)
    {
        try
        {
            var v = el.GetCachedPropertyValue(propId);
            return v is int i ? i : 0;
        }
        catch { return 0; }
    }

    private static UiaRect ExtractRect(IUIAutomationElement el)
    {
        try
        {
            var raw = el.GetCachedPropertyValue(UIA_PropertyIds.UIA_BoundingRectanglePropertyId);
            if (raw is double[] arr && arr.Length == 4)
            {
                return new UiaRect
                {
                    Left = (int)Math.Round(arr[0]),
                    Top = (int)Math.Round(arr[1]),
                    Right = (int)Math.Round(arr[0] + arr[2]),
                    Bottom = (int)Math.Round(arr[1] + arr[3]),
                };
            }
        }
        catch { }
        return new UiaRect();
    }

    private static UiaRect TagRectToUiaRect(tagRECT r) => new()
    {
        Left = r.left,
        Top = r.top,
        Right = r.right,
        Bottom = r.bottom,
    };

    private static string EscapeSendKeys(string input)
    {
        var sb = new System.Text.StringBuilder(input.Length);
        foreach (char c in input)
        {
            if (c is '+' or '^' or '%' or '~' or '(' or ')' or '{' or '}' or '[' or ']')
                sb.Append('{').Append(c).Append('}');
            else
                sb.Append(c);
        }
        return sb.ToString();
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _queue.CompleteAdding();
        _workerThread.Join(1000);
        _queue.Dispose();
    }
}
