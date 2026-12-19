using System.Text.Json.Serialization;

namespace WinSkydive.WinDriver.Models;

public sealed class UiaRect
{
    [JsonPropertyName("left")]
    public int Left { get; set; }

    [JsonPropertyName("top")]
    public int Top { get; set; }

    [JsonPropertyName("right")]
    public int Right { get; set; }

    [JsonPropertyName("bottom")]
    public int Bottom { get; set; }

    [JsonIgnore]
    public int Width => Right - Left;

    [JsonIgnore]
    public int Height => Bottom - Top;
}

public sealed class UiaControlInfo
{
    [JsonPropertyName("ref")]
    public int Ref { get; set; }

    [JsonPropertyName("type")]
    public string Type { get; set; } = string.Empty;

    [JsonPropertyName("name")]
    public string Name { get; set; } = string.Empty;

    [JsonPropertyName("automation_id")]
    public string AutomationId { get; set; } = string.Empty;

    [JsonPropertyName("rect")]
    public UiaRect Rect { get; set; } = new();

    [JsonPropertyName("patterns")]
    public List<string> Patterns { get; set; } = [];

    [JsonPropertyName("value_preview")]
    public string ValuePreview { get; set; } = string.Empty;

    [JsonPropertyName("has_focus")]
    public bool HasFocus { get; set; }
}

public sealed class UiaSnapshotResult
{
    [JsonPropertyName("snapshot_id")]
    public string SnapshotId { get; set; } = string.Empty;

    [JsonPropertyName("hwnd")]
    public long Hwnd { get; set; }

    [JsonPropertyName("process")]
    public string Process { get; set; } = string.Empty;

    [JsonPropertyName("title")]
    public string Title { get; set; } = string.Empty;

    [JsonPropertyName("elapsed_ms")]
    public long ElapsedMs { get; set; }

    [JsonPropertyName("truncated")]
    public bool Truncated { get; set; }

    [JsonPropertyName("nodes_visited")]
    public int NodesVisited { get; set; }

    [JsonPropertyName("controls")]
    public List<UiaControlInfo> Controls { get; set; } = [];
}

public sealed class UiaActResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("status")]
    public string Status { get; set; } = string.Empty;

    [JsonPropertyName("method_used")]
    public string MethodUsed { get; set; } = string.Empty;

    [JsonPropertyName("error")]
    public string? Error { get; set; }

    [JsonPropertyName("rect")]
    public UiaRect? Rect { get; set; }

    [JsonPropertyName("elapsed_ms")]
    public long ElapsedMs { get; set; }
}

public sealed class ScreenSettleResult
{
    [JsonPropertyName("changed")]
    public bool Changed { get; set; }

    [JsonPropertyName("frames_seen")]
    public int FramesSeen { get; set; }

    [JsonPropertyName("elapsed_ms")]
    public long ElapsedMs { get; set; }

    [JsonPropertyName("backend")]
    public string Backend { get; set; } = "dxgi";
}

public sealed class ScreenCaptureStateResult
{
    [JsonPropertyName("hwnd")]
    public long Hwnd { get; set; }

    [JsonPropertyName("process")]
    public string Process { get; set; } = string.Empty;

    [JsonPropertyName("title")]
    public string Title { get; set; } = string.Empty;

    [JsonPropertyName("screen_hash")]
    public string ScreenHash { get; set; } = string.Empty;

    [JsonPropertyName("backend")]
    public string Backend { get; set; } = "dxgi";

    [JsonPropertyName("redacted")]
    public bool Redacted { get; set; }

    [JsonPropertyName("capture_rect")]
    public CaptureRect CaptureRect { get; set; } = new();

    [JsonPropertyName("dpi_scale")]
    public double DpiScale { get; set; } = 1.0;

    [JsonPropertyName("jpeg_b64")]
    public string? JpegB64 { get; set; }
}
