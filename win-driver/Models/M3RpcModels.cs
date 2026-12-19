using System.Text.Json.Serialization;

namespace WinSkydive.WinDriver.Models;

public sealed class CaptureRect
{
    [JsonPropertyName("left")]
    public int Left { get; set; }

    [JsonPropertyName("top")]
    public int Top { get; set; }

    [JsonPropertyName("width")]
    public int Width { get; set; }

    [JsonPropertyName("height")]
    public int Height { get; set; }
}

public sealed class OcrWordInfo
{
    [JsonPropertyName("text")]
    public string Text { get; set; } = string.Empty;

    [JsonPropertyName("rect")]
    public CaptureRect Rect { get; set; } = new();

    [JsonPropertyName("cx")]
    public int Cx { get; set; }

    [JsonPropertyName("cy")]
    public int Cy { get; set; }
}

public sealed class OcrLineInfo
{
    [JsonPropertyName("text")]
    public string Text { get; set; } = string.Empty;

    [JsonPropertyName("rect")]
    public CaptureRect Rect { get; set; } = new();

    [JsonPropertyName("cx")]
    public int Cx { get; set; }

    [JsonPropertyName("cy")]
    public int Cy { get; set; }

    [JsonPropertyName("words")]
    public List<OcrWordInfo> Words { get; set; } = [];
}

public sealed class OcrScanResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; } = true;

    [JsonPropertyName("redacted")]
    public bool Redacted { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }

    [JsonPropertyName("hwnd")]
    public long Hwnd { get; set; }

    [JsonPropertyName("process")]
    public string Process { get; set; } = string.Empty;

    [JsonPropertyName("elapsed_ms")]
    public long ElapsedMs { get; set; }

    [JsonPropertyName("capture_rect")]
    public CaptureRect CaptureRect { get; set; } = new();

    [JsonPropertyName("lines")]
    public List<OcrLineInfo> Lines { get; set; } = [];
}

public sealed class OcrMatchInfo
{
    [JsonPropertyName("text")]
    public string Text { get; set; } = string.Empty;

    [JsonPropertyName("score")]
    public double Score { get; set; }

    [JsonPropertyName("cx")]
    public int Cx { get; set; }

    [JsonPropertyName("cy")]
    public int Cy { get; set; }

    [JsonPropertyName("rect")]
    public CaptureRect Rect { get; set; } = new();
}

public sealed class OcrFindTextResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; } = true;

    [JsonPropertyName("redacted")]
    public bool Redacted { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }

    [JsonPropertyName("query")]
    public string Query { get; set; } = string.Empty;

    [JsonPropertyName("elapsed_ms")]
    public long ElapsedMs { get; set; }

    [JsonPropertyName("matches")]
    public List<OcrMatchInfo> Matches { get; set; } = [];
}

public sealed class InputActionResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("action")]
    public string Action { get; set; } = string.Empty;

    [JsonPropertyName("error")]
    public string? Error { get; set; }

    [JsonPropertyName("phys_x")]
    public int? PhysX { get; set; }

    [JsonPropertyName("phys_y")]
    public int? PhysY { get; set; }

    [JsonPropertyName("elapsed_ms")]
    public long ElapsedMs { get; set; }
}

public sealed class OverlayBadgeItem
{
    [JsonPropertyName("label")]
    public string Label { get; set; } = string.Empty;

    [JsonPropertyName("x")]
    public int X { get; set; }

    [JsonPropertyName("y")]
    public int Y { get; set; }
}
