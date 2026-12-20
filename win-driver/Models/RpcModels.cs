using System.Text.Json;
using System.Text.Json.Serialization;

namespace WinSkydive.WinDriver.Models;

public sealed class RpcRequest
{
    [JsonPropertyName("id")]
    public string Id { get; set; } = string.Empty;

    [JsonPropertyName("method")]
    public string Method { get; set; } = string.Empty;

    [JsonPropertyName("params")]
    public JsonElement? Params { get; set; }

    [JsonPropertyName("trace_id")]
    public string? TraceId { get; set; }
}

public sealed class RpcResponse
{
    [JsonPropertyName("id")]
    public string Id { get; set; } = string.Empty;

    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("result")]
    public object? Result { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }

    public static RpcResponse Success(string id, object? result) => new()
    {
        Id = id,
        Ok = true,
        Result = result,
        Error = null
    };

    public static RpcResponse Fail(string id, string error) => new()
    {
        Id = id,
        Ok = false,
        Result = null,
        Error = error
    };
}

public sealed class RpcEvent
{
    [JsonPropertyName("event")]
    public string Event { get; set; } = string.Empty;

    [JsonPropertyName("data")]
    public object? Data { get; set; }
}

public sealed class AppEntry
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = string.Empty;

    [JsonPropertyName("app_id")]
    public string AppId { get; set; } = string.Empty;

    [JsonPropertyName("is_uwp")]
    public bool IsUwp { get; set; }
}

public sealed class WindowInfo
{
    [JsonPropertyName("hwnd")]
    public long Hwnd { get; set; }

    [JsonPropertyName("title")]
    public string Title { get; set; } = string.Empty;

    [JsonPropertyName("process")]
    public string Process { get; set; } = string.Empty;

    [JsonPropertyName("pid")]
    public uint Pid { get; set; }

    [JsonPropertyName("is_minimized")]
    public bool IsMinimized { get; set; }
}

public sealed class SystemPingResult
{
    [JsonPropertyName("status")]
    public string Status { get; set; } = "ok";

    [JsonPropertyName("elevated")]
    public bool Elevated { get; set; }

    [JsonPropertyName("dpi_mode")]
    public string DpiMode { get; set; } = "PerMonitorV2";

    [JsonPropertyName("indexed_apps")]
    public int IndexedApps { get; set; }
}

public sealed class AppListResult
{
    [JsonPropertyName("apps")]
    public List<AppEntry> Apps { get; set; } = [];

    [JsonPropertyName("windows")]
    public List<WindowInfo> Windows { get; set; } = [];
}

public sealed class LaunchResult
{
    [JsonPropertyName("status")]
    public string Status { get; set; } = string.Empty; // "focused" | "launched"

    [JsonPropertyName("hwnd")]
    public long Hwnd { get; set; }

    [JsonPropertyName("title")]
    public string Title { get; set; } = string.Empty;

    [JsonPropertyName("process")]
    public string Process { get; set; } = string.Empty;

    [JsonPropertyName("app_id")]
    public string? AppId { get; set; }

    [JsonPropertyName("elapsed_ms")]
    public long ElapsedMs { get; set; }
}

public sealed class CloseResult
{
    [JsonPropertyName("status")]
    public string Status { get; set; } = string.Empty; // "closed" | "prompt_blocked" | "blocked" | "not_found" | "error"

    [JsonPropertyName("method")]
    public string Method { get; set; } = string.Empty; // "wm_close" | "close_main_window" | "kill" | "none"

    [JsonPropertyName("closed_count")]
    public int ClosedCount { get; set; }

    [JsonPropertyName("dialog_title")]
    public string? DialogTitle { get; set; }

    [JsonPropertyName("message")]
    public string? Message { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }

    [JsonPropertyName("remaining_windows")]
    public List<WindowInfo> RemainingWindows { get; set; } = [];

    [JsonPropertyName("elapsed_ms")]
    public long ElapsedMs { get; set; }
}
