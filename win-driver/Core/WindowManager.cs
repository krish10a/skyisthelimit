using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using WinSkydive.WinDriver.Models;

namespace WinSkydive.WinDriver.Core;

public sealed class WindowManager
{
    private const int DWMWA_CLOAKED = 14;
    private const int SW_RESTORE = 9;
    private const int SW_SHOW = 5;
    private const uint ASFW_ANY = 0xFFFFFFFF;
    private const uint WM_CLOSE = 0x0010;
    private const uint GW_OWNER = 4;

    private static readonly HashSet<string> ProtectedProcesses = new(StringComparer.OrdinalIgnoreCase)
    {
        "windriver", "dwm", "csrss", "winlogon", "lsass", "system", "svchost", "smss", "services",
    };

    private static readonly HashSet<string> ProtectedShellClasses = new(StringComparer.OrdinalIgnoreCase)
    {
        "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    };

    private static readonly string[] SaveDialogKeywords =
    [
        "save", "unsaved", "confirm", "exit", "close tabs", "keep editing", "discard",
    ];

    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern bool EnumChildWindows(IntPtr hWndParent, EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern bool IsWindow(IntPtr hWnd);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

    [DllImport("user32.dll")]
    private static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll")]
    private static extern int GetWindowTextLength(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern bool BringWindowToTop(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    private static extern bool AllowSetForegroundWindow(uint dwProcessId);

    [DllImport("user32.dll")]
    private static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();

    [DllImport("dwmapi.dll")]
    private static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);

    public List<WindowInfo> ListWindows()
    {
        var results = new List<WindowInfo>();

        EnumWindows((hwnd, _) =>
        {
            if (!IsWindowVisible(hwnd)) return true;

            int len = GetWindowTextLength(hwnd);
            if (len <= 0) return true;

            // Filter out cloaked UWP/virtual-desktop hidden windows.
            if (IsCloaked(hwnd)) return true;

            var sb = new StringBuilder(len + 1);
            GetWindowText(hwnd, sb, sb.Capacity);
            var title = sb.ToString().Trim();
            if (string.IsNullOrEmpty(title)) return true;

            GetWindowThreadProcessId(hwnd, out uint pid);
            var procName = SafeGetProcessName(pid);

            results.Add(new WindowInfo
            {
                Hwnd = hwnd.ToInt64(),
                Title = title,
                Process = procName,
                Pid = pid,
                IsMinimized = IsIconic(hwnd),
            });
            return true;
        }, IntPtr.Zero);

        return results;
    }

    public WindowInfo? GetForeground()
    {
        var hwnd = GetForegroundWindow();
        if (hwnd == IntPtr.Zero) return null;

        var sb = new StringBuilder(512);
        GetWindowText(hwnd, sb, sb.Capacity);
        GetWindowThreadProcessId(hwnd, out uint pid);

        return new WindowInfo
        {
            Hwnd = hwnd.ToInt64(),
            Title = sb.ToString().Trim(),
            Process = SafeGetProcessName(pid),
            Pid = pid,
            IsMinimized = IsIconic(hwnd),
        };
    }

    public WindowInfo? FindMatchingWindow(string query)
    {
        if (string.IsNullOrWhiteSpace(query)) return null;
        var q = AppIndexer.Normalize(query);
        var candidates = AppIndexer.ExpandAliases(q);
        var windows = ListWindows();

        // Exact title or process match first
        foreach (var c in candidates)
        {
            var match = windows.FirstOrDefault(w =>
                AppIndexer.Normalize(w.Title) == c ||
                AppIndexer.Normalize(w.Process) == c);
            if (match is not null) return match;
        }

        // Substring match (prefer exact process name over loose title hit)
        foreach (var c in candidates)
        {
            var byProc = windows.FirstOrDefault(w =>
                AppIndexer.Normalize(w.Process).Contains(c, StringComparison.Ordinal));
            if (byProc is not null) return byProc;
        }

        foreach (var c in candidates)
        {
            var byTitle = windows.FirstOrDefault(w =>
                AppIndexer.Normalize(w.Title).Contains(c, StringComparison.Ordinal));
            if (byTitle is not null) return byTitle;
        }

        return null;
    }

    public bool FocusWindow(long hwndValue)
    {
        var target = new IntPtr(hwndValue);
        if (target == IntPtr.Zero || !IsWindowVisible(target))
            return false;

        try
        {
            AllowSetForegroundWindow(ASFW_ANY);

            var fg = GetForegroundWindow();
            uint currentThread = GetCurrentThreadId();
            uint fgThread = fg != IntPtr.Zero ? GetWindowThreadProcessId(fg, out _) : 0;
            uint targetThread = GetWindowThreadProcessId(target, out _);

            bool attachedFg = false;
            bool attachedTarget = false;

            try
            {
                if (fgThread != 0 && fgThread != currentThread)
                    attachedFg = AttachThreadInput(currentThread, fgThread, true);
                if (targetThread != 0 && targetThread != currentThread && targetThread != fgThread)
                    attachedTarget = AttachThreadInput(currentThread, targetThread, true);

                if (IsIconic(target))
                    ShowWindow(target, SW_RESTORE);
                else
                    ShowWindow(target, SW_SHOW);

                BringWindowToTop(target);
                SetForegroundWindow(target);
            }
            finally
            {
                if (attachedTarget) AttachThreadInput(currentThread, targetThread, false);
                if (attachedFg) AttachThreadInput(currentThread, fgThread, false);
            }

            return GetForegroundWindow() == target || !IsIconic(target);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[WindowManager] FocusWindow failed for 0x{hwndValue:X}: {ex.Message}");
            return false;
        }
    }

    private static string SafeGetClassName(IntPtr hwnd)
    {
        var sb = new StringBuilder(128);
        GetClassName(hwnd, sb, sb.Capacity);
        return sb.ToString();
    }

    private static bool IsProtectedWindow(IntPtr hwnd, string processName)
    {
        if (ProtectedProcesses.Contains(processName)) return true;
        var cls = SafeGetClassName(hwnd);
        if (string.Equals(processName, "explorer", StringComparison.OrdinalIgnoreCase))
        {
            // Allow closing normal File Explorer folder windows (CabinetWClass), never desktop/taskbar!
            return ProtectedShellClasses.Contains(cls) || !string.Equals(cls, "CabinetWClass", StringComparison.OrdinalIgnoreCase);
        }
        return false;
    }

    private uint ResolveRealPid(IntPtr hwnd, uint outerPid, string outerProc)
    {
        if (!string.Equals(outerProc, "ApplicationFrameHost", StringComparison.OrdinalIgnoreCase))
            return outerPid;

        uint childPid = outerPid;
        EnumChildWindows(hwnd, (child, _) =>
        {
            GetWindowThreadProcessId(child, out uint pid);
            if (pid != 0 && pid != outerPid)
            {
                childPid = pid;
                return false;
            }
            return true;
        }, IntPtr.Zero);
        return childPid;
    }

    private WindowInfo? FindOwnedSaveDialog(uint ownerPid)
    {
        WindowInfo? found = null;
        EnumWindows((hwnd, _) =>
        {
            if (!IsWindowVisible(hwnd) || IsCloaked(hwnd)) return true;
            GetWindowThreadProcessId(hwnd, out uint pid);
            if (pid != ownerPid) return true;

            var cls = SafeGetClassName(hwnd);
            var sb = new StringBuilder(256);
            GetWindowText(hwnd, sb, sb.Capacity);
            var title = sb.ToString().Trim();
            bool hasOwner = GetWindow(hwnd, GW_OWNER) != IntPtr.Zero;

            if (hasOwner || cls == "#32770")
            {
                var lower = title.ToLowerInvariant();
                if (SaveDialogKeywords.Any(k => lower.Contains(k, StringComparison.Ordinal)) || cls == "#32770")
                {
                    found = new WindowInfo
                    {
                        Hwnd = hwnd.ToInt64(),
                        Title = string.IsNullOrEmpty(title) ? "Confirm dialog" : title,
                        Process = SafeGetProcessName(pid),
                        Pid = pid,
                    };
                    return false;
                }
            }
            return true;
        }, IntPtr.Zero);
        return found;
    }

    public List<WindowInfo> FindAllMatchingWindows(string query)
    {
        var q = AppIndexer.Normalize(query);
        if (q is "active" or "current" or "this" or "this window" or "active window")
        {
            var fg = GetForeground();
            return fg is not null ? [fg] : [];
        }

        var candidates = AppIndexer.ExpandAliases(q);
        var windows = ListWindows();
        var matches = new List<WindowInfo>();

        foreach (var w in windows)
        {
            var np = AppIndexer.Normalize(w.Process);
            var nt = AppIndexer.Normalize(w.Title);
            if (candidates.Any(c => np == c || nt == c || np.Contains(c, StringComparison.Ordinal) || nt.Contains(c, StringComparison.Ordinal)))
            {
                matches.Add(w);
            }
        }
        return matches;
    }

    public async Task<CloseResult> CloseWindowByHwndAsync(long hwndValue, bool force = false)
    {
        var sw = Stopwatch.StartNew();
        var hwnd = new IntPtr(hwndValue);
        if (hwnd == IntPtr.Zero || !IsWindow(hwnd))
            return new CloseResult { Status = "not_found", Method = "none", Message = $"Window {hwndValue} not found.", ElapsedMs = sw.ElapsedMilliseconds };

        GetWindowThreadProcessId(hwnd, out uint pid);
        var procName = SafeGetProcessName(pid);
        var sb = new StringBuilder(256);
        GetWindowText(hwnd, sb, sb.Capacity);
        var win = new WindowInfo { Hwnd = hwndValue, Title = sb.ToString().Trim(), Process = procName, Pid = pid };
        return await CloseTargetsAsync([win], force, sw).ConfigureAwait(false);
    }

    public async Task<CloseResult> CloseAppAsync(string query, bool force = false, bool closeAll = true)
    {
        var sw = Stopwatch.StartNew();
        if (string.IsNullOrWhiteSpace(query))
            return new CloseResult { Status = "error", Error = "EMPTY_QUERY", ElapsedMs = sw.ElapsedMilliseconds };

        // Hard safety blocklist check on raw query
        var normQ = AppIndexer.Normalize(query);
        if (ProtectedProcesses.Contains(normQ))
        {
            DriverLogger.Warn("app.close.blocked", $"Refused closing protected process '{query}'");
            return new CloseResult
            {
                Status = "blocked",
                Method = "none",
                Error = "PROTECTED_PROCESS",
                Message = $"Refused to close protected system/agent process '{query}'.",
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        var targets = FindAllMatchingWindows(query);
        if (targets.Count == 0)
        {
            return new CloseResult
            {
                Status = "not_found",
                Method = "none",
                Message = $"No open window matched '{query}'.",
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        // Check shell protection (allow CabinetWClass folder windows, block desktop/taskbar).
        var safeTargets = new List<WindowInfo>();
        foreach (var t in targets)
        {
            if (IsProtectedWindow(new IntPtr(t.Hwnd), t.Process))
            {
                DriverLogger.Warn("app.close.blocked", $"Refused closing protected window hwnd={t.Hwnd} proc={t.Process} title={t.Title}");
                return new CloseResult
                {
                    Status = "blocked",
                    Method = "none",
                    Error = "PROTECTED_WINDOW",
                    Message = $"Refused to close protected Windows shell window ({t.Process}).",
                    ElapsedMs = sw.ElapsedMilliseconds,
                };
            }
            safeTargets.Add(t);
        }

        if (!closeAll && safeTargets.Count > 1)
            safeTargets = [safeTargets[0]];

        return await CloseTargetsAsync(safeTargets, force, sw).ConfigureAwait(false);
    }

    private async Task<CloseResult> CloseTargetsAsync(List<WindowInfo> targets, bool force, Stopwatch sw)
    {
        // Stage 1: Graceful WM_CLOSE
        foreach (var t in targets)
        {
            var realPid = ResolveRealPid(new IntPtr(t.Hwnd), t.Pid, t.Process);
            DriverLogger.Info("app.close.wm_close", $"Posting WM_CLOSE hwnd={t.Hwnd} proc={t.Process} real_pid={realPid} title='{t.Title}'");
            PostMessage(new IntPtr(t.Hwnd), WM_CLOSE, IntPtr.Zero, IntPtr.Zero);
        }

        // Poll up to 1200 ms (every 80 ms)
        var deadline = DateTime.UtcNow.AddMilliseconds(1200);
        while (DateTime.UtcNow < deadline)
        {
            await Task.Delay(80).ConfigureAwait(false);
            bool anyVisible = targets.Any(t =>
            {
                var h = new IntPtr(t.Hwnd);
                return IsWindow(h) && IsWindowVisible(h) && !IsCloaked(h);
            });
            if (!anyVisible)
            {
                sw.Stop();
                return new CloseResult
                {
                    Status = "closed",
                    Method = "wm_close",
                    ClosedCount = targets.Count,
                    ElapsedMs = sw.ElapsedMilliseconds,
                };
            }
        }

        // Stage 2: Unsaved-changes dialog detection (safe guard when force=false)
        if (!force)
        {
            foreach (var t in targets)
            {
                var realPid = ResolveRealPid(new IntPtr(t.Hwnd), t.Pid, t.Process);
                var dlg = FindOwnedSaveDialog(realPid);
                if (dlg is not null)
                {
                    FocusWindow(dlg.Hwnd);
                    sw.Stop();
                    DriverLogger.Warn("app.close.prompt_blocked", $"Unsaved/confirm dialog detected: '{dlg.Title}'");
                    return new CloseResult
                    {
                        Status = "prompt_blocked",
                        Method = "wm_close",
                        DialogTitle = dlg.Title,
                        Message = "App showed a save/confirm dialog; pass force=true or confirm manually.",
                        RemainingWindows = [t],
                        ElapsedMs = sw.ElapsedMilliseconds,
                    };
                }
            }
        }

        // Stage 3: Verified UWP / stubborn / tray-app shutdown
        int closedCount = 0;
        var remaining = new List<WindowInfo>();
        string lastMethod = "close_main_window";
        string? lastError = null;

        foreach (var t in targets)
        {
            var realPid = ResolveRealPid(new IntPtr(t.Hwnd), t.Pid, t.Process);
            if (realPid == 0 || string.Equals(SafeGetProcessName(realPid), "ApplicationFrameHost", StringComparison.OrdinalIgnoreCase))
            {
                remaining.Add(t);
                continue;
            }

            try
            {
                using var proc = Process.GetProcessById((int)realPid);
                if (!proc.HasExited)
                {
                    if (!force)
                    {
                        lastMethod = "close_main_window";
                        try { proc.CloseMainWindow(); } catch { }
                        if (proc.WaitForExit(500))
                        {
                            closedCount++;
                            continue;
                        }
                    }

                    lastMethod = "kill";
                    proc.Kill(entireProcessTree: false);
                    if (proc.WaitForExit(1500))
                    {
                        closedCount++;
                    }
                    else
                    {
                        remaining.Add(t);
                        lastError = "PROCESS_DID_NOT_EXIT";
                    }
                }
                else
                {
                    closedCount++;
                }
            }
            catch (System.ComponentModel.Win32Exception ex)
            {
                lastError = ex.NativeErrorCode == 5 ? "ELEVATION_REQUIRED" : $"WIN32_{ex.NativeErrorCode}: {ex.Message}";
                remaining.Add(t);
                DriverLogger.Error("app.close.kill_failed", lastError, new { pid = realPid, proc = t.Process });
            }
            catch (ArgumentException)
            {
                // Already exited.
                closedCount++;
            }
        }

        sw.Stop();
        bool allGone = remaining.Count == 0;
        return new CloseResult
        {
            Status = allGone ? "closed" : "error",
            Method = lastMethod,
            ClosedCount = closedCount,
            Error = allGone ? null : lastError,
            RemainingWindows = remaining,
            ElapsedMs = sw.ElapsedMilliseconds,
        };
    }

    private static bool IsCloaked(IntPtr hwnd)
    {
        try
        {
            int hr = DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, out int cloaked, sizeof(int));
            return hr == 0 && cloaked != 0;
        }
        catch
        {
            return false;
        }
    }

    private static string SafeGetProcessName(uint pid)
    {
        if (pid == 0) return string.Empty;
        try
        {
            using var proc = Process.GetProcessById((int)pid);
            return proc.ProcessName;
        }
        catch
        {
            return string.Empty;
        }
    }
}
