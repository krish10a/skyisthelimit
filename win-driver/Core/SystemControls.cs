using System.Runtime.InteropServices;
using System.Windows;

namespace WinSkydive.WinDriver.Core;

/// <summary>
/// Rung 0 zero-dependency native media, volume, and clipboard helpers.
/// Media/volume keys are tagged with InputHooks.AGENT_INPUT_TAG so they never trigger user.interrupt.
/// Clipboard access runs safely on the WPF STA dispatcher and respects PrivacyGuard.
/// </summary>
public sealed class SystemControls
{
    private const uint INPUT_KEYBOARD = 1;
    private const uint KEYEVENTF_KEYUP = 0x0002;

    private const ushort VK_VOLUME_MUTE = 0xAD;
    private const ushort VK_VOLUME_DOWN = 0xAE;
    private const ushort VK_VOLUME_UP = 0xAF;
    private const ushort VK_MEDIA_NEXT_TRACK = 0xB0;
    private const ushort VK_MEDIA_PREV_TRACK = 0xB1;
    private const ushort VK_MEDIA_STOP = 0xB2;
    private const ushort VK_MEDIA_PLAY_PAUSE = 0xB3;

    [StructLayout(LayoutKind.Sequential)]
    private struct INPUT
    {
        public uint type;
        public InputUnion U;
    }

    [StructLayout(LayoutKind.Explicit)]
    private struct InputUnion
    {
        [FieldOffset(0)] public KEYBDINPUT ki;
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

    [DllImport("user32.dll")]
    private static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    private readonly WindowManager _windows;

    public SystemControls(WindowManager windows)
    {
        _windows = windows;
    }

    public object Media(string action, int steps = 1)
    {
        int safeSteps = Math.Clamp(steps, 1, 10);
        string act = action.Trim().ToLowerInvariant();
        ushort vk = act switch
        {
            "play_pause" or "pause" or "play" => VK_MEDIA_PLAY_PAUSE,
            "next" => VK_MEDIA_NEXT_TRACK,
            "prev" or "previous" => VK_MEDIA_PREV_TRACK,
            "stop" => VK_MEDIA_STOP,
            "mute" => VK_VOLUME_MUTE,
            "volume_up" => VK_VOLUME_UP,
            "volume_down" => VK_VOLUME_DOWN,
            _ => throw new ArgumentException($"UNKNOWN_MEDIA_ACTION: {action}"),
        };

        var inputs = new List<INPUT>(safeSteps * 2);
        for (int i = 0; i < safeSteps; i++)
        {
            inputs.Add(MakeKey(vk, false));
            inputs.Add(MakeKey(vk, true));
        }

        uint sent = SendInput((uint)inputs.Count, inputs.ToArray(), Marshal.SizeOf<INPUT>());
        return new { ok = sent > 0, action = act, steps = safeSteps };
    }

    public Task<object> ClipboardGetAsync(int maxChars = 4000)
    {
        var fg = _windows.GetForeground();
        if (PrivacyGuard.IsBlocked(fg?.Process, fg?.Title))
        {
            return Task.FromResult<object>(new
            {
                ok = false,
                redacted = true,
                error = "BLOCKED_PRIVACY_WINDOW",
                text = "",
                truncated = false,
            });
        }

        int safeMax = Math.Clamp(maxChars, 1, 50_000);
        var tcs = new TaskCompletionSource<object>(TaskCreationOptions.RunContinuationsAsynchronously);

        void ReadOnSta()
        {
            int delayMs = 15;
            Exception? lastEx = null;
            for (int attempt = 0; attempt < 5; attempt++)
            {
                try
                {
                    string raw = System.Windows.Clipboard.ContainsText()
                        ? System.Windows.Clipboard.GetText()
                        : string.Empty;
                    bool truncated = raw.Length > safeMax;
                    string text = truncated ? raw[..safeMax] : raw;
                    tcs.SetResult(new { ok = true, redacted = false, text, truncated, length = raw.Length, attempts = attempt + 1 });
                    return;
                }
                catch (Exception ex)
                {
                    lastEx = ex;
                    if (attempt < 4)
                    {
                        Thread.Sleep(delayMs);
                        delayMs = Math.Min(120, delayMs * 2);
                    }
                }
            }
            tcs.SetResult(new { ok = false, redacted = false, error = lastEx?.Message ?? "CLIPBOARD_LOCKED", text = "", truncated = false });
        }

        var dispatcher = System.Windows.Application.Current?.Dispatcher;
        if (dispatcher is not null)
            dispatcher.InvokeAsync(ReadOnSta);
        else
            RunOnTempSta(ReadOnSta);

        return tcs.Task;
    }

    public Task<object> ClipboardSetAsync(string text)
    {
        var tcs = new TaskCompletionSource<object>(TaskCreationOptions.RunContinuationsAsynchronously);

        void WriteOnSta()
        {
            int delayMs = 15;
            Exception? lastEx = null;
            for (int attempt = 0; attempt < 5; attempt++)
            {
                try
                {
                    System.Windows.Clipboard.SetText(text ?? string.Empty);
                    tcs.SetResult(new { ok = true, length = (text ?? string.Empty).Length, attempts = attempt + 1 });
                    return;
                }
                catch (Exception ex)
                {
                    lastEx = ex;
                    if (attempt < 4)
                    {
                        Thread.Sleep(delayMs);
                        delayMs = Math.Min(120, delayMs * 2);
                    }
                }
            }
            tcs.SetResult(new { ok = false, error = lastEx?.Message ?? "CLIPBOARD_LOCKED" });
        }

        var dispatcher = System.Windows.Application.Current?.Dispatcher;
        if (dispatcher is not null)
            dispatcher.InvokeAsync(WriteOnSta);
        else
            RunOnTempSta(WriteOnSta);

        return tcs.Task;
    }

    private static void RunOnTempSta(Action work)
    {
        var th = new Thread(() => work()) { IsBackground = true };
        th.SetApartmentState(ApartmentState.STA);
        th.Start();
        th.Join(2000);
    }

    private static INPUT MakeKey(ushort vk, bool keyUp) => new()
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
                dwExtraInfo = (IntPtr)InputHooks.AGENT_INPUT_TAG,
            }
        }
    };
}
