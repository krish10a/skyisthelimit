using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices.WindowsRuntime;
using Windows.Globalization;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;
using WinSkydive.WinDriver.Models;

namespace WinSkydive.WinDriver.Core;

/// <summary>
/// Rung 2.5: Native Windows WinRT OCR ($0 local, zero third-party OCR NuGet packages).
/// Enforces PrivacyGuard before OCR and projects all bounding boxes into absolute physical screen pixels.
/// </summary>
public sealed class OcrWorker
{
    private readonly WindowManager _windows;
    private readonly DxgiCapture _capture;
    private OcrEngine? _engine;
    private bool _initAttempted;

    public OcrWorker(WindowManager windows, DxgiCapture capture)
    {
        _windows = windows;
        _capture = capture;
    }

    private OcrEngine? EnsureEngine()
    {
        if (_initAttempted) return _engine;
        _initAttempted = true;
        try
        {
            _engine = OcrEngine.TryCreateFromUserProfileLanguages()
                ?? OcrEngine.TryCreateFromLanguage(new Language("en-US"));
            if (_engine is not null)
                Console.WriteLine($"[OcrWorker] Initialized WinRT OcrEngine ({_engine.RecognizerLanguage.LanguageTag})");
            else
                Console.Error.WriteLine("[OcrWorker] WinRT OcrEngine returned null.");
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[OcrWorker] WinRT OcrEngine init failed: {ex.Message}");
        }
        return _engine;
    }

    public async Task<OcrScanResult> ScanAsync(long? hwnd = null)
    {
        var sw = Stopwatch.StartNew();
        var winInfo = hwnd is > 0
            ? _windows.ListWindows().FirstOrDefault(w => w.Hwnd == hwnd.Value)
            : _windows.GetForeground();

        string proc = winInfo?.Process ?? string.Empty;
        string title = winInfo?.Title ?? string.Empty;
        long targetHwnd = hwnd is > 0 ? hwnd.Value : (winInfo?.Hwnd ?? 0);

        if (PrivacyGuard.IsBlocked(proc, title))
        {
            sw.Stop();
            return new OcrScanResult
            {
                Ok = false,
                Redacted = true,
                Error = "BLOCKED_PRIVACY_WINDOW",
                Hwnd = targetHwnd,
                Process = proc,
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        var engine = EnsureEngine();
        if (engine is null)
        {
            sw.Stop();
            return new OcrScanResult
            {
                Ok = false,
                Error = "OCR_ENGINE_UNAVAILABLE",
                Hwnd = targetHwnd,
                Process = proc,
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        var rect = targetHwnd > 0
            ? _capture.GetWindowCaptureRect(targetHwnd)
            : _capture.GetPrimaryCaptureRect();

        using var bmp = _capture.CaptureBitmap(rect);
        using var softwareBmp = ConvertToSoftwareBitmap(bmp);
        var ocrResult = await engine.RecognizeAsync(softwareBmp).AsTask().ConfigureAwait(false);

        var lines = new List<OcrLineInfo>(ocrResult.Lines.Count);
        foreach (var line in ocrResult.Lines)
        {
            var words = new List<OcrWordInfo>(line.Words.Count);
            int minX = int.MaxValue, minY = int.MaxValue, maxX = int.MinValue, maxY = int.MinValue;

            foreach (var w in line.Words)
            {
                var b = w.BoundingRect;
                int wx = rect.Left + (int)Math.Round(b.X);
                int wy = rect.Top + (int)Math.Round(b.Y);
                int ww = Math.Max(1, (int)Math.Round(b.Width));
                int wh = Math.Max(1, (int)Math.Round(b.Height));

                minX = Math.Min(minX, wx);
                minY = Math.Min(minY, wy);
                maxX = Math.Max(maxX, wx + ww);
                maxY = Math.Max(maxY, wy + wh);

                words.Add(new OcrWordInfo
                {
                    Text = w.Text,
                    Rect = new CaptureRect { Left = wx, Top = wy, Width = ww, Height = wh },
                    Cx = wx + ww / 2,
                    Cy = wy + wh / 2,
                });
            }

            if (words.Count == 0) continue;
            var lineRect = new CaptureRect
            {
                Left = minX,
                Top = minY,
                Width = Math.Max(1, maxX - minX),
                Height = Math.Max(1, maxY - minY),
            };
            lines.Add(new OcrLineInfo
            {
                Text = line.Text,
                Rect = lineRect,
                Cx = lineRect.Left + lineRect.Width / 2,
                Cy = lineRect.Top + lineRect.Height / 2,
                Words = words,
            });
        }

        sw.Stop();
        return new OcrScanResult
        {
            Ok = true,
            Redacted = false,
            Hwnd = targetHwnd,
            Process = proc,
            ElapsedMs = sw.ElapsedMilliseconds,
            CaptureRect = rect,
            Lines = lines,
        };
    }

    public async Task<OcrFindTextResult> FindTextAsync(string query, long? hwnd = null, bool exact = false)
    {
        var sw = Stopwatch.StartNew();
        if (string.IsNullOrWhiteSpace(query))
        {
            return new OcrFindTextResult { Ok = false, Error = "EMPTY_QUERY", Query = query };
        }

        var scan = await ScanAsync(hwnd).ConfigureAwait(false);
        if (!scan.Ok)
        {
            sw.Stop();
            return new OcrFindTextResult
            {
                Ok = false,
                Redacted = scan.Redacted,
                Error = scan.Error,
                Query = query,
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        string q = query.Trim().ToLowerInvariant();
        var matches = new List<OcrMatchInfo>();

        foreach (var line in scan.Lines)
        {
            // Word-level matches first (tighter click box)
            foreach (var w in line.Words)
            {
                double score = ScoreText(w.Text.ToLowerInvariant(), q, exact);
                if (score > 0)
                {
                    matches.Add(new OcrMatchInfo
                    {
                        Text = w.Text,
                        Score = score,
                        Cx = w.Cx,
                        Cy = w.Cy,
                        Rect = w.Rect,
                    });
                }
            }

            // Line-level match for multi-word queries
            if (q.Contains(' ') || matches.Count == 0)
            {
                double score = ScoreText(line.Text.ToLowerInvariant(), q, exact);
                if (score > 0)
                {
                    matches.Add(new OcrMatchInfo
                    {
                        Text = line.Text,
                        Score = Math.Max(0.1, score - (q.Contains(' ') ? 0.0 : 0.05)),
                        Cx = line.Cx,
                        Cy = line.Cy,
                        Rect = line.Rect,
                    });
                }
            }
        }

        sw.Stop();
        return new OcrFindTextResult
        {
            Ok = true,
            Query = query,
            ElapsedMs = sw.ElapsedMilliseconds,
            Matches = matches.OrderByDescending(m => m.Score).Take(10).ToList(),
        };
    }

    private static double ScoreText(string candidate, string query, bool exact)
    {
        if (candidate == query) return 1.0;
        if (exact) return 0.0;
        if (candidate.StartsWith(query, StringComparison.Ordinal)) return 0.9;
        if (candidate.Contains(query, StringComparison.Ordinal)) return 0.78;
        return 0.0;
    }

    private static SoftwareBitmap ConvertToSoftwareBitmap(Bitmap bmp)
    {
        // Lock pixel buffer directly into BGRA8 byte[] -> SoftwareBitmap (fast, zero disk/PNG overhead).
        var lockRect = new Rectangle(0, 0, bmp.Width, bmp.Height);
        var data = bmp.LockBits(lockRect, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
        try
        {
            int bytes = Math.Abs(data.Stride) * bmp.Height;
            var pixels = new byte[bytes];
            System.Runtime.InteropServices.Marshal.Copy(data.Scan0, pixels, 0, bytes);
            var sb = new SoftwareBitmap(BitmapPixelFormat.Bgra8, bmp.Width, bmp.Height, BitmapAlphaMode.Premultiplied);
            sb.CopyFromBuffer(pixels.AsBuffer());
            return sb;
        }
        finally
        {
            bmp.UnlockBits(data);
        }
    }
}
