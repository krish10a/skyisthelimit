using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;

namespace WinSkydive.WinDriver.Core;

/// <summary>
/// Registers global hotkeys using Sky is the Limit's fallback chain:
/// Ctrl+Space -> Alt+Space -> Ctrl+Alt+Space.
/// Dynamically registers global Escape ONLY while busy or review_sheet is active.
/// </summary>
public sealed class GlobalHotkeyManager : IDisposable
{
    private const int WM_HOTKEY = 0x0312;
    private const int ID_TOGGLE = 0x5753; // "WS"
    private const int ID_ESCAPE = 0x4553; // "ES"
    private const int ID_VOICE = 0x5643;  // "VC"

    private const uint MOD_ALT = 0x0001;
    private const uint MOD_CONTROL = 0x0002;
    private const uint MOD_SHIFT = 0x0004;
    private const uint MOD_NOREPEAT = 0x4000;

    private const uint VK_SPACE = 0x20;
    private const uint VK_ESCAPE = 0x1B;

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool UnregisterHotKey(IntPtr hWnd, int id);

    private readonly Action _onToggle;
    private readonly Action _onEscape;
    private readonly Action? _onVoiceToggle;
    private HwndSource? _hwndSource;
    private bool _escapeRegistered;
    private bool _toggleRegistered;
    private bool _voiceRegistered;

    public string ActiveToggleHotkey { get; private set; } = "none";
    public string ActiveVoiceHotkey { get; private set; } = "none";

    public GlobalHotkeyManager(Action onToggle, Action onEscape, Action? onVoiceToggle = null)
    {
        _onToggle = onToggle;
        _onEscape = onEscape;
        _onVoiceToggle = onVoiceToggle;
    }

    public void Attach(Window window)
    {
        var helper = new WindowInteropHelper(window);
        helper.EnsureHandle();
        _hwndSource = HwndSource.FromHwnd(helper.Handle);
        _hwndSource?.AddHook(WndProc);
        RegisterToggleFallback(helper.Handle);
        if (_onVoiceToggle is not null)
            RegisterVoiceFallback(helper.Handle);
    }

    private void RegisterVoiceFallback(IntPtr hwnd)
    {
        (uint Mod, string Name)[] candidates =
        [
            (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, "Ctrl+Shift+Space"),
            (MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, "Alt+Shift+Space"),
        ];

        foreach (var (mod, name) in candidates)
        {
            if (RegisterHotKey(hwnd, ID_VOICE, mod, VK_SPACE))
            {
                _voiceRegistered = true;
                ActiveVoiceHotkey = name;
                Console.WriteLine($"[Hotkeys] Registered voice hotkey: {name}");
                return;
            }
        }
        Console.Error.WriteLine("[Hotkeys] Warning: could not register voice toggle hotkey.");
    }

    private void RegisterToggleFallback(IntPtr hwnd)
    {
        (uint Mod, string Name)[] candidates =
        [
            (MOD_CONTROL | MOD_NOREPEAT, "Ctrl+Space"),
            (MOD_ALT | MOD_NOREPEAT, "Alt+Space"),
            (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, "Ctrl+Alt+Space"),
        ];

        foreach (var (mod, name) in candidates)
        {
            if (RegisterHotKey(hwnd, ID_TOGGLE, mod, VK_SPACE))
            {
                _toggleRegistered = true;
                ActiveToggleHotkey = name;
                Console.WriteLine($"[Hotkeys] Registered toggle hotkey: {name}");
                return;
            }
        }

        Console.Error.WriteLine("[Hotkeys] Warning: could not register any toggle hotkey fallback.");
    }

    public void SetEscapeArmed(bool armed)
    {
        if (_hwndSource is null) return;
        IntPtr hwnd = _hwndSource.Handle;
        if (armed && !_escapeRegistered)
        {
            _escapeRegistered = RegisterHotKey(hwnd, ID_ESCAPE, MOD_NOREPEAT, VK_ESCAPE);
        }
        else if (!armed && _escapeRegistered)
        {
            UnregisterHotKey(hwnd, ID_ESCAPE);
            _escapeRegistered = false;
        }
    }

    private IntPtr WndProc(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled)
    {
        if (msg == WM_HOTKEY)
        {
            int id = wParam.ToInt32();
            if (id == ID_TOGGLE)
            {
                _onToggle();
                handled = true;
            }
            else if (id == ID_ESCAPE)
            {
                _onEscape();
                handled = true;
            }
            else if (id == ID_VOICE)
            {
                _onVoiceToggle?.Invoke();
                handled = true;
            }
        }
        return IntPtr.Zero;
    }

    public void Dispose()
    {
        if (_hwndSource is not null)
        {
            SetEscapeArmed(false);
            if (_toggleRegistered)
            {
                UnregisterHotKey(_hwndSource.Handle, ID_TOGGLE);
                _toggleRegistered = false;
            }
            if (_voiceRegistered)
            {
                UnregisterHotKey(_hwndSource.Handle, ID_VOICE);
                _voiceRegistered = false;
            }
            _hwndSource.RemoveHook(WndProc);
            _hwndSource = null;
        }
    }
}
