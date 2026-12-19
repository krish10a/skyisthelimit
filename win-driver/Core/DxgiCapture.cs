using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using SharpGen.Runtime;
using Vortice.Direct3D;
using Vortice.Direct3D11;
using Vortice.DXGI;
using WinSkydive.WinDriver.Models;

namespace WinSkydive.WinDriver.Core;

/// <summary>
/// Optimus-safe DXGI Desktop Duplication dirty-rect change detector with GDI BitBlt fallback.
/// Enumerates ALL IDXGIAdapter1 + IDXGIOutput pairs so hybrid laptops (Intel/AMD iGPU + RTX 2050)
/// attach D3D11 to the adapter physically driving the display.
/// </summary>
public sealed class DxgiCapture : IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    private struct WIN32_RECT { public int Left; public int Top; public int Right; public int Bottom; }

    [DllImport("user32.dll")]
    private static extern bool GetWindowRect(IntPtr hWnd, out WIN32_RECT lpRect);

    [DllImport("user32.dll")]
    private static extern uint GetDpiForWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern uint GetDpiForSystem();

    private readonly object _lock = new();
    private readonly WindowManager _windows;

    private ID3D11Device? _device;
    private IDXGIOutputDuplication? _duplication;
    private bool _dxgiUnavailable;
    private string _activeBackend = "uninitialized";
    private int _desktopWidth;
    private int _desktopHeight;

    private CancellationTokenSource? _streamCts;
    private Task? _streamTask;
    private string? _lastStreamHash;
    private long _lastStreamHwnd;
    private bool _lastStreamRedacted;

    public bool IsStreaming => _streamTask is not null && !_streamTask.IsCompleted;

    public event Action<ScreenCaptureStateResult>? FrameReady;

    public string ActiveBackend
    {
        get { lock (_lock) return _activeBackend; }
    }

    public DxgiCapture(WindowManager windows)
    {
        _windows = windows;
    }

    private bool EnsureDxgiInitialized()
    {
        if (_dxgiUnavailable) return false;
        if (_duplication is not null) return true;

        try
        {
            using var factory = DXGI.CreateDXGIFactory1<IDXGIFactory1>();

            for (uint aIdx = 0; factory.EnumAdapters1(aIdx, out IDXGIAdapter1 adapter).Success; aIdx++)
            {
                using (adapter)
                {
                    var adesc = adapter.Description1;
                    for (uint oIdx = 0; adapter.EnumOutputs(oIdx, out IDXGIOutput output).Success; oIdx++)
                    {
                        using (output)
                        {
                            var odesc = output.Description;
                            var bounds = odesc.DesktopCoordinates;
                            int w = bounds.Right - bounds.Left;
                            int h = bounds.Bottom - bounds.Top;
                            if (w <= 0 || h <= 0) continue;

                            // Prefer the output covering the primary origin (0,0), or first attached output.
                            bool coversOrigin = bounds.Left <= 0 && bounds.Top <= 0 && bounds.Right > 0 && bounds.Bottom > 0;
                            if (!coversOrigin && aIdx == 0 && oIdx == 0 && !odesc.AttachedToDesktop)
                                continue;

                            try
                            {
                                using var output1 = output.QueryInterface<IDXGIOutput1>();
                                var hr = D3D11.D3D11CreateDevice(
                                    adapter,
                                    DriverType.Unknown,
                                    DeviceCreationFlags.None,
                                    [FeatureLevel.Level_11_1, FeatureLevel.Level_11_0, FeatureLevel.Level_10_0],
                                    out ID3D11Device? dev);

                                if (hr.Failure || dev is null)
                                    continue;

                                try
                                {
                                    var dup = output1.DuplicateOutput(dev);
                                    _device = dev;
                                    _duplication = dup;
                                    _desktopWidth = w;
                                    _desktopHeight = h;
                                    _activeBackend = "dxgi";
                                    Console.WriteLine($"[DxgiCapture] Initialized DXGI on adapter={adesc.Description} output={odesc.DeviceName} ({w}x{h})");
                                    return true;
                                }
                                catch
                                {
                                    dev.Dispose();
                                }
                            }
                            catch
                            {
                                // Try next adapter/output pair.
                            }
                        }
                    }
                }
            }

            Console.WriteLine("[DxgiCapture] DXGI duplication unavailable on all adapters; using gdi_fallback.");
            _dxgiUnavailable = true;
            _activeBackend = "gdi_fallback";
            return false;
        }
        catch (Exception ex)
        {
            Console.WriteLine($"[DxgiCapture] DXGI init error ({ex.Message}); using gdi_fallback.");
            _dxgiUnavailable = true;
            _activeBackend = "gdi_fallback";
            return false;
        }
    }

    private void ResetDxgi()
    {
        try { _duplication?.Dispose(); } catch { }
        try { _device?.Dispose(); } catch { }
        _duplication = null;
        _device = null;
    }

    public Task<ScreenSettleResult> WaitSettleAsync(
        int timeoutMs = 3000,
        int quietMs = 350,
        bool minChange = true)
    {
        return Task.Run(() => WaitSettleInternal(timeoutMs, quietMs, minChange));
    }

    private ScreenSettleResult WaitSettleInternal(int timeoutMs, int quietMs, bool minChange)
    {
        int safeTimeout = Math.Clamp(timeoutMs, 100, 15000);
        int safeQuiet = Math.Clamp(quietMs, 100, 5000);
        var sw = Stopwatch.StartNew();

        lock (_lock)
        {
            if (EnsureDxgiInitialized())
            {
                return WaitSettleDxgi(safeTimeout, safeQuiet, minChange, sw);
            }
            return WaitSettleGdi(safeTimeout, safeQuiet, minChange, sw);
        }
    }

    private ScreenSettleResult WaitSettleDxgi(int timeoutMs, int quietMs, bool minChange, Stopwatch sw)
    {
        int framesSeen = 0;
        bool changed = false;
        long lastChangeMs = sw.ElapsedMilliseconds;

        while (sw.ElapsedMilliseconds < timeoutMs)
        {
            int remaining = (int)Math.Max(10, Math.Min(100, timeoutMs - sw.ElapsedMilliseconds));
            try
            {
                var res = _duplication!.AcquireNextFrame((uint)remaining, out var frameInfo, out var desktopResource);
                if (res.Success)
                {
                    try
                    {
                        bool hasDirty = frameInfo.TotalMetadataBufferSize > 0 || frameInfo.AccumulatedFrames > 0;
                        if (hasDirty)
                        {
                            framesSeen++;
                            changed = true;
                            lastChangeMs = sw.ElapsedMilliseconds;
                        }
                    }
                    finally
                    {
                        desktopResource?.Dispose();
                        _duplication.ReleaseFrame();
                    }
                }
                else if (res == Vortice.DXGI.ResultCode.AccessLost)
                {
                    ResetDxgi();
                    if (!EnsureDxgiInitialized())
                    {
                        return WaitSettleGdi(timeoutMs, quietMs, minChange, sw);
                    }
                }
                // WaitTimeout means no new frame arrived during this poll slice.
            }
            catch (SharpGenException ex) when (ex.ResultCode == Vortice.DXGI.ResultCode.AccessLost)
            {
                ResetDxgi();
                if (!EnsureDxgiInitialized())
                {
                    return WaitSettleGdi(timeoutMs, quietMs, minChange, sw);
                }
            }
            catch (SharpGenException ex) when (ex.ResultCode == Vortice.DXGI.ResultCode.WaitTimeout)
            {
                // Quiet frame slice.
            }

            long quietElapsed = sw.ElapsedMilliseconds - lastChangeMs;
            if ((!minChange || changed) && quietElapsed >= quietMs)
            {
                sw.Stop();
                return new ScreenSettleResult
                {
                    Changed = changed,
                    FramesSeen = framesSeen,
                    ElapsedMs = sw.ElapsedMilliseconds,
                    Backend = "dxgi",
                };
            }
        }

        sw.Stop();
        return new ScreenSettleResult
        {
            Changed = changed,
            FramesSeen = framesSeen,
            ElapsedMs = sw.ElapsedMilliseconds,
            Backend = "dxgi",
        };
    }

    private ScreenSettleResult WaitSettleGdi(int timeoutMs, int quietMs, bool minChange, Stopwatch sw)
    {
        _activeBackend = "gdi_fallback";
        string prevHash = ComputeGdiSampleHash();
        int framesSeen = 0;
        bool changed = false;
        long lastChangeMs = sw.ElapsedMilliseconds;

        while (sw.ElapsedMilliseconds < timeoutMs)
        {
            Thread.Sleep(80);
            string nextHash = ComputeGdiSampleHash();
            if (nextHash != prevHash)
            {
                prevHash = nextHash;
                framesSeen++;
                changed = true;
                lastChangeMs = sw.ElapsedMilliseconds;
            }
            long quietElapsed = sw.ElapsedMilliseconds - lastChangeMs;
            if ((!minChange || changed) && quietElapsed >= quietMs)
                break;
        }

        sw.Stop();
        return new ScreenSettleResult
        {
            Changed = changed,
            FramesSeen = framesSeen,
            ElapsedMs = sw.ElapsedMilliseconds,
            Backend = "gdi_fallback",
        };
    }

    public Task<ScreenCaptureStateResult> CaptureStateAsync(
        int maxWidth = 1280,
        int quality = 70,
        bool includeImage = false)
    {
        return Task.Run(() => CaptureStateInternal(maxWidth, quality, includeImage));
    }

    public CaptureRect GetPrimaryCaptureRect()
    {
        var screen = System.Windows.Forms.Screen.PrimaryScreen;
        var bounds = screen?.Bounds ?? new Rectangle(0, 0, Math.Max(1, _desktopWidth), Math.Max(1, _desktopHeight));
        return new CaptureRect
        {
            Left = bounds.Left,
            Top = bounds.Top,
            Width = Math.Max(1, bounds.Width),
            Height = Math.Max(1, bounds.Height),
        };
    }

    public CaptureRect GetWindowCaptureRect(long hwnd)
    {
        if (hwnd > 0 && GetWindowRect(new IntPtr(hwnd), out var r))
        {
            int w = r.Right - r.Left;
            int h = r.Bottom - r.Top;
            if (w > 10 && h > 10)
            {
                return new CaptureRect { Left = r.Left, Top = r.Top, Width = w, Height = h };
            }
        }
        return GetPrimaryCaptureRect();
    }

    public Bitmap CaptureBitmap(CaptureRect rect)
    {
        var bmp = new Bitmap(Math.Max(1, rect.Width), Math.Max(1, rect.Height), PixelFormat.Format32bppArgb);
        using (var g = Graphics.FromImage(bmp))
        {
            g.CopyFromScreen(rect.Left, rect.Top, 0, 0, new Size(rect.Width, rect.Height));
        }
        return bmp;
    }

    private static double GetDpiScaleForWindow(long hwnd)
    {
        try
        {
            uint dpi = hwnd > 0 ? GetDpiForWindow(new IntPtr(hwnd)) : GetDpiForSystem();
            return dpi > 0 ? Math.Round(dpi / 96.0, 2) : 1.0;
        }
        catch
        {
            return 1.0;
        }
    }

    private ScreenCaptureStateResult CaptureStateInternal(int maxWidth, int quality, bool includeImage)
    {
        var fg = _windows.GetForeground();
        string proc = fg?.Process ?? string.Empty;
        string title = fg?.Title ?? string.Empty;
        long hwnd = fg?.Hwnd ?? 0;

        if (PrivacyGuard.IsBlocked(proc, title))
        {
            return new ScreenCaptureStateResult
            {
                Hwnd = hwnd,
                Process = proc,
                Title = title,
                ScreenHash = "REDACTED",
                Backend = ActiveBackend,
                Redacted = true,
                CaptureRect = GetPrimaryCaptureRect(),
                DpiScale = GetDpiScaleForWindow(hwnd),
                JpegB64 = null,
            };
        }

        string backend;
        lock (_lock)
        {
            backend = EnsureDxgiInitialized() ? "dxgi" : "gdi_fallback";
        }

        var rect = GetPrimaryCaptureRect();
        using var bmp = CaptureBitmap(rect);
        string hash = HashBitmapSample(bmp);
        string? jpegB64 = null;

        if (includeImage)
        {
            int targetW = Math.Clamp(maxWidth, 320, rect.Width);
            int targetH = (int)Math.Round(rect.Height * (targetW / (double)rect.Width));
            using var resized = targetW < rect.Width ? new Bitmap(bmp, new Size(targetW, targetH)) : null;
            var toEncode = resized ?? bmp;

            var codec = ImageCodecInfo.GetImageEncoders().First(c => c.FormatID == ImageFormat.Jpeg.Guid);
            using var encParams = new EncoderParameters(1);
            encParams.Param[0] = new EncoderParameter(Encoder.Quality, (long)Math.Clamp(quality, 30, 95));

            using var ms = new MemoryStream();
            toEncode.Save(ms, codec, encParams);
            jpegB64 = Convert.ToBase64String(ms.ToArray());
        }

        return new ScreenCaptureStateResult
        {
            Hwnd = hwnd,
            Process = proc,
            Title = title,
            ScreenHash = hash,
            Backend = backend,
            Redacted = false,
            CaptureRect = rect,
            DpiScale = GetDpiScaleForWindow(hwnd),
            JpegB64 = jpegB64,
        };
    }

    private static string ComputeGdiSampleHash()
    {
        try
        {
            var bounds = System.Windows.Forms.Screen.PrimaryScreen?.Bounds ?? new Rectangle(0, 0, 1280, 720);
            int sw = 64, sh = 36;
            using var bmp = new Bitmap(sw, sh, PixelFormat.Format24bppRgb);
            using var full = new Bitmap(bounds.Width, bounds.Height, PixelFormat.Format24bppRgb);
            using (var gFull = Graphics.FromImage(full))
            {
                gFull.CopyFromScreen(bounds.Location, Point.Empty, bounds.Size);
            }
            using (var gSmall = Graphics.FromImage(bmp))
            {
                gSmall.DrawImage(full, 0, 0, sw, sh);
            }
            return HashBitmapSample(bmp);
        }
        catch
        {
            return "ERR";
        }
    }

    private static string HashBitmapSample(Bitmap bmp)
    {
        // Fast deterministic SHA-256 over sampled scanlines (zero giant byte array allocation).
        using var sha = SHA256.Create();
        int stepY = Math.Max(1, bmp.Height / 32);
        int stepX = Math.Max(1, bmp.Width / 32);
        var buf = new byte[4];
        for (int y = 0; y < bmp.Height; y += stepY)
        {
            for (int x = 0; x < bmp.Width; x += stepX)
            {
                var c = bmp.GetPixel(x, y);
                buf[0] = c.R;
                buf[1] = c.G;
                buf[2] = c.B;
                buf[3] = c.A;
                sha.TransformBlock(buf, 0, 4, null, 0);
            }
        }
        sha.TransformFinalBlock([], 0, 0);
        return Convert.ToHexString(sha.Hash!)[..16].ToLowerInvariant();
    }

    public void StartStream(double maxFps = 1.0, int maxWidth = 1024, int quality = 65)
    {
        StopStream();
        double safeFps = Math.Clamp(maxFps, 0.25, 4.0);
        int intervalMs = Math.Max(250, (int)Math.Round(1000.0 / safeFps));

        _lastStreamHash = null;
        _lastStreamHwnd = -1;
        _lastStreamRedacted = false;

        _streamCts = new CancellationTokenSource();
        var ct = _streamCts.Token;
        _streamTask = Task.Run(() => StreamLoopAsync(intervalMs, maxWidth, quality, ct), ct);
        Console.WriteLine($"[DxgiCapture] Started change-gated stream (max_fps={safeFps:0.0}, interval={intervalMs}ms)");
    }

    public void StopStream()
    {
        var cts = Interlocked.Exchange(ref _streamCts, null);
        if (cts is not null)
        {
            cts.Cancel();
            try { _streamTask?.Wait(500); } catch { }
            cts.Dispose();
        }
        _streamTask = null;
        _lastStreamHash = null;
        _lastStreamHwnd = -1;
        _lastStreamRedacted = false;
    }

    private async Task StreamLoopAsync(int intervalMs, int maxWidth, int quality, CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            try
            {
                var fg = _windows.GetForeground();
                long hwnd = fg?.Hwnd ?? 0;
                string proc = fg?.Process ?? string.Empty;
                string title = fg?.Title ?? string.Empty;

                if (PrivacyGuard.IsBlocked(proc, title))
                {
                    if (!_lastStreamRedacted || hwnd != _lastStreamHwnd)
                    {
                        _lastStreamRedacted = true;
                        _lastStreamHwnd = hwnd;
                        _lastStreamHash = "REDACTED";
                        FrameReady?.Invoke(new ScreenCaptureStateResult
                        {
                            Hwnd = hwnd,
                            Process = proc,
                            Title = title,
                            ScreenHash = "REDACTED",
                            Backend = ActiveBackend,
                            Redacted = true,
                            CaptureRect = GetPrimaryCaptureRect(),
                            DpiScale = GetDpiScaleForWindow(hwnd),
                            JpegB64 = null,
                        });
                    }
                }
                else
                {
                    var probe = CaptureStateInternal(maxWidth, quality, includeImage: false);
                    bool changed = _lastStreamRedacted
                        || probe.ScreenHash != _lastStreamHash
                        || probe.Hwnd != _lastStreamHwnd;

                    if (changed)
                    {
                        var full = CaptureStateInternal(maxWidth, quality, includeImage: true);
                        _lastStreamRedacted = false;
                        _lastStreamHwnd = full.Hwnd;
                        _lastStreamHash = full.ScreenHash;
                        FrameReady?.Invoke(full);
                    }
                }
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"[DxgiCapture] Stream tick error: {ex.Message}");
            }

            try
            {
                await Task.Delay(intervalMs, ct).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                break;
            }
        }
    }

    public void Dispose()
    {
        StopStream();
        lock (_lock)
        {
            ResetDxgi();
        }
    }
}
