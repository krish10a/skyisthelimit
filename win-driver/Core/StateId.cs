using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;

namespace WinSkydive.WinDriver.Core;

/// <summary>
/// Fast deterministic observation-bound state_id generator (NOCA freshness guard).
/// Hashes foreground_hwnd | window_rect | monitor_dpi | uia_root_signature.
/// </summary>
public static class StateId
{
    [StructLayout(LayoutKind.Sequential)]
    private struct RECT { public int Left; public int Top; public int Right; public int Bottom; }

    [DllImport("user32.dll")]
    private static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

    [DllImport("user32.dll")]
    private static extern uint GetDpiForWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern uint GetDpiForSystem();

    public static string Compute(WindowManager windows, string uiaRootSignature = "")
    {
        var fg = windows.GetForeground();
        long hwnd = fg?.Hwnd ?? 0;
        string rect = "0,0,0,0";
        if (hwnd > 0 && GetWindowRect(new IntPtr(hwnd), out var r))
            rect = $"{r.Left},{r.Top},{r.Right - r.Left},{r.Bottom - r.Top}";
        uint dpi = 96;
        try
        {
            dpi = hwnd > 0 ? GetDpiForWindow(new IntPtr(hwnd)) : GetDpiForSystem();
        }
        catch { }

        string raw = $"{hwnd}|{rect}|{dpi}|{uiaRootSignature}";
        byte[] hash = SHA256.HashData(Encoding.UTF8.GetBytes(raw));
        return Convert.ToHexString(hash)[..12].ToLowerInvariant();
    }
}
