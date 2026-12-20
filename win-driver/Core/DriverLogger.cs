using System.IO;
using System.Text.Json;

namespace WinSkydive.WinDriver.Core;

/// <summary>
/// Rotating C# structured logger (%LOCALAPPDATA%\WinSkydive\logs\windriver.log, 5 MB x 3)
/// that also emits structured driver.log events to AgentCore for unified trace.jsonl correlation.
/// </summary>
public static class DriverLogger
{
    private const long MaxBytes = 5L * 1024 * 1024;
    private const int MaxBackups = 3;

    private static readonly object LockObj = new();
    private static readonly string LogDir = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "WinSkydive",
        "logs");
    private static readonly string LogFile = Path.Combine(LogDir, "windriver.log");

    public static readonly AsyncLocal<string?> CurrentTraceId = new();

    public static event Action<string, string, object?>? LogEmitted;

    public static string LogsDirectory => LogDir;

    public static void Info(string eventName, string message, object? data = null)
        => Write("INFO", eventName, message, data, forward: false);

    public static void Warn(string eventName, string message, object? data = null)
        => Write("WARN", eventName, message, data, forward: true);

    public static void Error(string eventName, string message, object? data = null)
        => Write("ERROR", eventName, message, data, forward: true);

    public static void Trace(string level, string eventName, string message, object? data = null)
        => Write(level, eventName, message, data, forward: true);

    private static void Write(string level, string eventName, string message, object? data, bool forward)
    {
        string ts = DateTime.UtcNow.ToString("O");
        string traceId = string.IsNullOrWhiteSpace(CurrentTraceId.Value) ? "sys" : CurrentTraceId.Value!;
        string dataJson = string.Empty;
        if (data is not null)
        {
            try { dataJson = JsonSerializer.Serialize(data); } catch { }
        }
        string line = $"[{ts}] [{level}] [{traceId}] [{eventName}] {message}" +
                      (string.IsNullOrEmpty(dataJson) ? string.Empty : $" | {dataJson}");

        lock (LockObj)
        {
            try
            {
                Directory.CreateDirectory(LogDir);
                RotateIfNeeded();
                File.AppendAllText(LogFile, line + Environment.NewLine);
            }
            catch { }
        }

        if (level == "ERROR")
            Console.Error.WriteLine($"[DriverLogger] {line}");

        if (forward)
        {
            try { LogEmitted?.Invoke(level, eventName, new { trace_id = traceId, message, data }); } catch { }
        }
    }

    private static void RotateIfNeeded()
    {
        if (!File.Exists(LogFile)) return;
        if (new FileInfo(LogFile).Length < MaxBytes) return;

        for (int i = MaxBackups; i >= 1; i--)
        {
            string src = i == 1 ? LogFile : $"{LogFile}.{i - 1}";
            string dst = $"{LogFile}.{i}";
            if (File.Exists(src))
            {
                if (File.Exists(dst)) File.Delete(dst);
                File.Move(src, dst);
            }
        }
    }
}
