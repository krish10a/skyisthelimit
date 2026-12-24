using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading.Channels;
using WinSkydive.WinDriver.Models;

namespace WinSkydive.WinDriver.Core;

/// <summary>
/// DPI-exact Win32 SendInput + low-level WH_MOUSE_LL / WH_KEYBOARD_LL user-interrupt hooks.
/// Every synthetic event is tagged with AGENT_INPUT_TAG ("AGNT" = 0x41474E54) so hooks
/// never self-interrupt on the agent's own actions.
/// </summary>
public sealed class InputHooks : IDisposable
{
    public const long AGENT_INPUT_TAG = 0x41474E54;

    private const int WH_KEYBOARD_LL = 13;
    private const int WH_MOUSE_LL = 14;
    private const int WM_MOUSEMOVE = 0x0200;
    private const int WM_KEYDOWN = 0x0100;
    private const int WM_SYSKEYDOWN = 0x0104;

    private const int SM_XVIRTUALSCREEN = 76;
    private const int SM_YVIRTUALSCREEN = 77;
    private const int SM_CXVIRTUALSCREEN = 78;
    private const int SM_CYVIRTUALSCREEN = 79;

    private const uint INPUT_MOUSE = 0;
    private const uint INPUT_KEYBOARD = 1;

    private const uint MOUSEEVENTF_MOVE = 0x0001;
    private const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
    private const uint MOUSEEVENTF_LEFTUP = 0x0004;
    private const uint MOUSEEVENTF_RIGHTDOWN = 0x0008;
    private const uint MOUSEEVENTF_RIGHTUP = 0x0010;
    private const uint MOUSEEVENTF_WHEEL = 0x0800;
    private const uint MOUSEEVENTF_VIRTUALDESK = 0x4000;
    private const uint MOUSEEVENTF_ABSOLUTE = 0x8000;

    private const uint KEYEVENTF_KEYUP = 0x0002;
    private const uint KEYEVENTF_UNICODE = 0x0004;

    private const int VK_ESCAPE = 0x1B;
    private const int VK_SHIFT = 0x10;
    private const int VK_CONTROL = 0x11;
    private const int VK_MENU = 0x12;
    private const int VK_LSHIFT = 0xA0;
    private const int VK_RSHIFT = 0xA1;
    private const int VK_LCONTROL = 0xA2;
    private const int VK_RCONTROL = 0xA3;
    private const int VK_LMENU = 0xA4;
    private const int VK_RMENU = 0xA5;
    private const int VK_LWIN = 0x5B;
    private const int VK_RWIN = 0x5C;

    private const int InterruptMoveThresholdPx = 12;
    private const long DoubleEscWindowMs = 450;

    private delegate IntPtr LowLevelProc(int nCode, IntPtr wParam, IntPtr lParam);

    [StructLayout(LayoutKind.Sequential)]
    private struct POINT { public int X; public int Y; }

    [StructLayout(LayoutKind.Sequential)]
    private struct MSLLHOOKSTRUCT
    {
        public POINT pt;
        public uint mouseData;
        public uint flags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct KBDLLHOOKSTRUCT
    {
        public uint vkCode;
        public uint scanCode;
        public uint flags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct INPUT
    {
        public uint type;
        public InputUnion U;
    }

    [StructLayout(LayoutKind.Explicit)]
    private struct InputUnion
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MOUSEINPUT
    {
        public int dx;
        public int dy;
        public uint mouseData;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct KEYBDINPUT
    {
        public ushort wVk;
        public ushort wScan;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr SetWindowsHookEx(int idHook, LowLevelProc lpfn, IntPtr hMod, uint dwThreadId);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool UnhookWindowsHookEx(IntPtr hhk);

    [DllImport("user32.dll")]
    private static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr GetModuleHandle(string? lpModuleName);

    [DllImport("user32.dll")]
    private static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    [DllImport("user32.dll")]
    private static extern int GetSystemMetrics(int nIndex);

    [DllImport("user32.dll")]
    private static extern bool GetCursorPos(out POINT lpPoint);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    private readonly record struct HookSignal(string EventName, string Reason);

    private readonly Channel<HookSignal> _channel = Channel.CreateUnbounded<HookSignal>();
    private readonly CancellationTokenSource _cts = new();
    private readonly Task _signalPump;

    // Keep delegates pinned on instance fields to prevent GC collection crash.
    private readonly LowLevelProc _mouseProc;
    private readonly LowLevelProc _kbdProc;
    private IntPtr _mouseHook;
    private IntPtr _kbdHook;

    private volatile bool _watchMode;
    private int _anchorX;
    private int _anchorY;
    private long _lastEscTickMs;
    private long _graceUntilTickMs;
    private bool _anchorInitialized;

    public event Action<string>? UserInterrupted;
    public event Action<string>? UserAborted;

    public bool IsWatchMode => _watchMode;

    public void SetGraceWindow(int durationMs = 1000)
    {
        _graceUntilTickMs = Environment.TickCount64 + Math.Clamp(durationMs, 0, 5000);
    }

    public InputHooks()
    {
        _mouseProc = MouseHookCallback;
        _kbdProc = KeyboardHookCallback;
        _signalPump = Task.Run(() => PumpSignalsAsync(_cts.Token));
    }

    public void InstallHooks()
    {
        if (_mouseHook != IntPtr.Zero || _kbdHook != IntPtr.Zero) return;
        IntPtr mod = GetModuleHandle(null);
        _mouseHook = SetWindowsHookEx(WH_MOUSE_LL, _mouseProc, mod, 0);
        _kbdHook = SetWindowsHookEx(WH_KEYBOARD_LL, _kbdProc, mod, 0);
        Console.WriteLine($"[InputHooks] Installed LL hooks (mouse={_mouseHook != IntPtr.Zero}, kbd={_kbdHook != IntPtr.Zero})");
    }

    public void SetWatchMode(bool enabled)
    {
        if (enabled)
        {
            if (GetCursorPos(out var pt))
            {
                _anchorX = pt.X;
                _anchorY = pt.Y;
                _anchorInitialized = true;
            }
            else
            {
                _anchorInitialized = false;
            }
            _lastEscTickMs = 0;
        }
        _watchMode = enabled;
    }

    private void UpdateAnchor(int x, int y)
    {
        _anchorX = x;
        _anchorY = y;
        _anchorInitialized = true;
    }

    private IntPtr MouseHookCallback(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0 && _watchMode && wParam == (IntPtr)WM_MOUSEMOVE)
        {
            if (Environment.TickCount64 < _graceUntilTickMs)
                return CallNextHookEx(_mouseHook, nCode, wParam, lParam);
            var info = Marshal.PtrToStructure<MSLLHOOKSTRUCT>(lParam);
            if (info.dwExtraInfo != (IntPtr)AGENT_INPUT_TAG)
            {
                if (!_anchorInitialized)
                {
                    _anchorX = info.pt.X;
                    _anchorY = info.pt.Y;
                    _anchorInitialized = true;
                }
                else
                {
                    int dx = info.pt.X - _anchorX;
                    int dy = info.pt.Y - _anchorY;
                    if ((dx * dx + dy * dy) > (InterruptMoveThresholdPx * InterruptMoveThresholdPx))
                    {
                        _watchMode = false;
                        _channel.Writer.TryWrite(new HookSignal("user.interrupt", "mouse_moved"));
                    }
                }
            }
        }
        return CallNextHookEx(_mouseHook, nCode, wParam, lParam);
    }

    private IntPtr KeyboardHookCallback(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0 && _watchMode && (wParam == (IntPtr)WM_KEYDOWN || wParam == (IntPtr)WM_SYSKEYDOWN))
        {
            var info = Marshal.PtrToStructure<KBDLLHOOKSTRUCT>(lParam);
            if (info.dwExtraInfo != (IntPtr)AGENT_INPUT_TAG)
            {
                int vk = (int)info.vkCode;
                if (vk == VK_ESCAPE)
                {
                    long now = Environment.TickCount64;
                    if (_lastEscTickMs > 0 && (now - _lastEscTickMs) <= DoubleEscWindowMs)
                    {
                        _watchMode = false;
                        _lastEscTickMs = 0;
                        _channel.Writer.TryWrite(new HookSignal("user.abort", "double_escape"));
                    }
                    else
                    {
                        _lastEscTickMs = now;
                    }
                }
                else if (!IsModifierKey(vk))
                {
                    _watchMode = false;
                    _channel.Writer.TryWrite(new HookSignal("user.interrupt", "keyboard_input"));
                }
            }
        }
        return CallNextHookEx(_kbdHook, nCode, wParam, lParam);
    }

    private static bool IsModifierKey(int vk) => vk is
        VK_SHIFT or VK_CONTROL or VK_MENU or
        VK_LSHIFT or VK_RSHIFT or VK_LCONTROL or VK_RCONTROL or
        VK_LMENU or VK_RMENU or VK_LWIN or VK_RWIN;

    private async Task PumpSignalsAsync(CancellationToken ct)
    {
        try
        {
            await foreach (var sig in _channel.Reader.ReadAllAsync(ct).ConfigureAwait(false))
            {
                if (sig.EventName == "user.abort")
                    UserAborted?.Invoke(sig.Reason);
                else
                    UserInterrupted?.Invoke(sig.Reason);
            }
        }
        catch (OperationCanceledException) { }
    }

    public static CaptureRect GetVirtualScreenBounds() => new()
    {
        Left = GetSystemMetrics(SM_XVIRTUALSCREEN),
        Top = GetSystemMetrics(SM_YVIRTUALSCREEN),
        Width = Math.Max(1, GetSystemMetrics(SM_CXVIRTUALSCREEN)),
        Height = Math.Max(1, GetSystemMetrics(SM_CYVIRTUALSCREEN)),
    };

    public static (int AbsX, int AbsY) PhysicalToAbsolute(int physX, int physY)
    {
        var v = GetVirtualScreenBounds();
        int dx = (int)Math.Round((physX - v.Left) * 65535.0 / Math.Max(1, v.Width - 1));
        int dy = (int)Math.Round((physY - v.Top) * 65535.0 / Math.Max(1, v.Height - 1));
        return (Math.Clamp(dx, 0, 65535), Math.Clamp(dy, 0, 65535));
    }

    public static (int PhysX, int PhysY) NormalizedToPhysical(double normX, double normY, CaptureRect rect)
    {
        int px = rect.Left + (int)Math.Round(Math.Clamp(normX, 0, 1000) / 1000.0 * rect.Width);
        int py = rect.Top + (int)Math.Round(Math.Clamp(normY, 0, 1000) / 1000.0 * rect.Height);
        return (px, py);
    }

    public InputActionResult ClickPhysical(int physX, int physY, string button = "left", long? expectedHwnd = null)
    {
        var sw = Stopwatch.StartNew();
        if (expectedHwnd is > 0 && GetForegroundWindow().ToInt64() != expectedHwnd.Value)
        {
            sw.Stop();
            return new InputActionResult
            {
                Ok = false,
                Action = "click_phys",
                Error = "FOREGROUND_CHANGED",
                PhysX = physX,
                PhysY = physY,
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        // Update anchor so subsequent physical moves are measured relative to the synthetic target.
        UpdateAnchor(physX, physY);

        var (absX, absY) = PhysicalToAbsolute(physX, physY);
        var moveFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;

        var inputs = new List<INPUT>
        {
            MakeMouseInput(absX, absY, 0, moveFlags)
        };

        string btn = button.Trim().ToLowerInvariant();
        if (btn == "right")
        {
            inputs.Add(MakeMouseInput(absX, absY, 0, MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
            inputs.Add(MakeMouseInput(absX, absY, 0, MOUSEEVENTF_RIGHTUP | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
        }
        else if (btn == "double")
        {
            inputs.Add(MakeMouseInput(absX, absY, 0, MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
            inputs.Add(MakeMouseInput(absX, absY, 0, MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
            inputs.Add(MakeMouseInput(absX, absY, 0, MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
            inputs.Add(MakeMouseInput(absX, absY, 0, MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
        }
        else
        {
            inputs.Add(MakeMouseInput(absX, absY, 0, MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
            inputs.Add(MakeMouseInput(absX, absY, 0, MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
        }

        SendInput((uint)inputs.Count, inputs.ToArray(), Marshal.SizeOf<INPUT>());
        sw.Stop();
        return new InputActionResult
        {
            Ok = true,
            Action = "click_phys",
            PhysX = physX,
            PhysY = physY,
            ElapsedMs = sw.ElapsedMilliseconds,
        };
    }

    public InputActionResult TypeUnicodeText(string text, bool enter = false, long? expectedHwnd = null)
    {
        var sw = Stopwatch.StartNew();
        if (expectedHwnd is > 0 && GetForegroundWindow().ToInt64() != expectedHwnd.Value)
        {
            sw.Stop();
            return new InputActionResult { Ok = false, Action = "type_text", Error = "FOREGROUND_CHANGED", ElapsedMs = sw.ElapsedMilliseconds };
        }

        var inputs = new List<INPUT>(text.Length * 2 + 2);
        foreach (char ch in text)
        {
            inputs.Add(MakeUnicodeKeyInput(ch, false));
            inputs.Add(MakeUnicodeKeyInput(ch, true));
        }
        if (enter)
        {
            inputs.Add(MakeVkKeyInput(0x0D, false));
            inputs.Add(MakeVkKeyInput(0x0D, true));
        }

        if (inputs.Count > 0)
            SendInput((uint)inputs.Count, inputs.ToArray(), Marshal.SizeOf<INPUT>());

        sw.Stop();
        return new InputActionResult { Ok = true, Action = "type_text", ElapsedMs = sw.ElapsedMilliseconds };
    }

    public InputActionResult SendKeyCombo(IReadOnlyList<string> keys)
    {
        var sw = Stopwatch.StartNew();
        var vks = keys.Select(MapKeyToVk).Where(v => v != 0).ToList();
        if (vks.Count == 0)
            return new InputActionResult { Ok = false, Action = "key_combo", Error = "NO_VALID_KEYS", ElapsedMs = sw.ElapsedMilliseconds };

        var inputs = new List<INPUT>(vks.Count * 2);
        foreach (var vk in vks) inputs.Add(MakeVkKeyInput(vk, false));
        for (int i = vks.Count - 1; i >= 0; i--) inputs.Add(MakeVkKeyInput(vks[i], true));

        SendInput((uint)inputs.Count, inputs.ToArray(), Marshal.SizeOf<INPUT>());
        sw.Stop();
        return new InputActionResult { Ok = true, Action = "key_combo", ElapsedMs = sw.ElapsedMilliseconds };
    }

    public InputActionResult Scroll(int delta, int? physX = null, int? physY = null)
    {
        var sw = Stopwatch.StartNew();
        var inputs = new List<INPUT>(2);
        if (physX.HasValue && physY.HasValue)
        {
            UpdateAnchor(physX.Value, physY.Value);
            var (ax, ay) = PhysicalToAbsolute(physX.Value, physY.Value);
            inputs.Add(MakeMouseInput(ax, ay, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK));
        }
        inputs.Add(MakeMouseInput(0, 0, unchecked((uint)delta), MOUSEEVENTF_WHEEL));
        SendInput((uint)inputs.Count, inputs.ToArray(), Marshal.SizeOf<INPUT>());
        sw.Stop();
        return new InputActionResult { Ok = true, Action = "scroll", PhysX = physX, PhysY = physY, ElapsedMs = sw.ElapsedMilliseconds };
    }

    private static INPUT MakeMouseInput(int dx, int dy, uint mouseData, uint flags) => new()
    {
        type = INPUT_MOUSE,
        U = new InputUnion
        {
            mi = new MOUSEINPUT
            {
                dx = dx,
                dy = dy,
                mouseData = mouseData,
                dwFlags = flags,
                time = 0,
                dwExtraInfo = (IntPtr)AGENT_INPUT_TAG,
            }
        }
    };

    private static INPUT MakeUnicodeKeyInput(char ch, bool keyUp) => new()
    {
        type = INPUT_KEYBOARD,
        U = new InputUnion
        {
            ki = new KEYBDINPUT
            {
                wVk = 0,
                wScan = ch,
                dwFlags = KEYEVENTF_UNICODE | (keyUp ? KEYEVENTF_KEYUP : 0),
                time = 0,
                dwExtraInfo = (IntPtr)AGENT_INPUT_TAG,
            }
        }
    };

    private static INPUT MakeVkKeyInput(ushort vk, bool keyUp) => new()
    {
        type = INPUT_KEYBOARD,
        U = new InputUnion
        {
            ki = new KEYBDINPUT
            {
                wVk = vk,
                wScan = 0,
                dwFlags = keyUp ? KEYEVENTF_KEYUP : 0,
                time = 0,
                dwExtraInfo = (IntPtr)AGENT_INPUT_TAG,
            }
        }
    };

    private static ushort MapKeyToVk(string key) => key.Trim().ToLowerInvariant() switch
    {
        "ctrl" or "control" => 0x11,
        "alt" => 0x12,
        "shift" => 0x10,
        "win" or "meta" or "super" => 0x5B,
        "enter" or "return" => 0x0D,
        "tab" => 0x09,
        "esc" or "escape" => 0x1B,
        "space" => 0x20,
        "backspace" => 0x08,
        "delete" or "del" => 0x2E,
        "up" => 0x26,
        "down" => 0x28,
        "left" => 0x25,
        "right" => 0x27,
        "home" => 0x24,
        "end" => 0x23,
        "pageup" or "pgup" => 0x21,
        "pagedown" or "pgdn" => 0x22,
        var s when s.Length == 1 && char.IsAsciiLetterOrDigit(s[0]) => (ushort)char.ToUpperInvariant(s[0]),
        _ => 0,
    };

    public void Dispose()
    {
        _watchMode = false;
        if (_mouseHook != IntPtr.Zero)
        {
            UnhookWindowsHookEx(_mouseHook);
            _mouseHook = IntPtr.Zero;
        }
        if (_kbdHook != IntPtr.Zero)
        {
            UnhookWindowsHookEx(_kbdHook);
            _kbdHook = IntPtr.Zero;
        }
        _cts.Cancel();
        _channel.Writer.TryComplete();
        try { _signalPump.Wait(500); } catch { }
        _cts.Dispose();
    }
}
