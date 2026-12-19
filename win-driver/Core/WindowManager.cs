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

    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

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
