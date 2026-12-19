using System.Diagnostics;
using System.IO;
using System.Text.Json;
using WinSkydive.WinDriver.Models;

namespace WinSkydive.WinDriver.Core;

public sealed class AppIndexer
{
    private static readonly string CacheDir = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "WinSkydive");

    private static readonly string CacheFile = Path.Combine(CacheDir, "apps_cache.json");

    private static readonly Dictionary<string, string[]> Aliases = new(StringComparer.OrdinalIgnoreCase)
    {
        ["whatsapp"] = ["whatsapp", "5319275A.WhatsAppDesktop"],
        ["vscode"] = ["visual studio code", "code"],
        ["code"] = ["visual studio code", "vscode"],
        ["vs code"] = ["visual studio code"],
        ["chrome"] = ["google chrome", "chrome"],
        ["edge"] = ["microsoft edge", "msedge"],
        ["teams"] = ["microsoft teams", "msteams"],
        ["word"] = ["word", "microsoft word"],
        ["excel"] = ["excel", "microsoft excel"],
        ["powerpoint"] = ["powerpoint", "microsoft powerpoint"],
        ["notepad"] = ["notepad"],
        ["calc"] = ["calculator"],
        ["calculator"] = ["calculator"],
        ["explorer"] = ["file explorer", "windows explorer"],
        ["files"] = ["file explorer"],
        ["terminal"] = ["windows terminal", "terminal"],
        ["wt"] = ["windows terminal", "terminal"],
        ["cmd"] = ["command prompt"],
        ["powershell"] = ["windows powershell", "powershell"],
        ["pwsh"] = ["powershell", "windows powershell"],
        ["paint"] = ["paint"],
        ["mspaint"] = ["paint"],
        ["taskmgr"] = ["task manager"],
        ["snip"] = ["snipping tool"],
        ["winword"] = ["word", "microsoft word"],
        ["settings"] = ["settings"],
        ["spotify"] = ["spotify"],
        ["slack"] = ["slack"],
        ["discord"] = ["discord"],
        ["telegram"] = ["telegram"],
    };

    private readonly object _lock = new();
    private List<AppEntry> _apps = [];

    public int Count
    {
        get { lock (_lock) return _apps.Count; }
    }

    public IReadOnlyList<AppEntry> GetAll()
    {
        lock (_lock) return _apps.ToList();
    }

    public async Task InitializeAsync()
    {
        if (TryLoadCache(out var cached) && cached.Count > 0)
        {
            lock (_lock) _apps = cached;
            Console.WriteLine($"[AppIndexer] Loaded {cached.Count} apps from cache: {CacheFile}");
            return;
        }

        await ReindexAsync().ConfigureAwait(false);
    }

    public async Task<int> ReindexAsync()
    {
        var sw = Stopwatch.StartNew();
        var entries = await QueryStartAppsAsync().ConfigureAwait(false);

        lock (_lock) _apps = entries;

        try
        {
            Directory.CreateDirectory(CacheDir);
            var json = JsonSerializer.Serialize(entries, new JsonSerializerOptions { WriteIndented = false });
            await File.WriteAllTextAsync(CacheFile, json).ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[AppIndexer] Failed to persist cache: {ex.Message}");
        }

        Console.WriteLine($"[AppIndexer] Indexed {entries.Count} StartApps in {sw.ElapsedMilliseconds} ms");
        return entries.Count;
    }

    private static bool TryLoadCache(out List<AppEntry> entries)
    {
        entries = [];
        try
        {
            if (!File.Exists(CacheFile)) return false;
            var json = File.ReadAllText(CacheFile);
            var parsed = JsonSerializer.Deserialize<List<AppEntry>>(json);
            if (parsed is null || parsed.Count == 0) return false;
            entries = parsed;
            return true;
        }
        catch
        {
            return false;
        }
    }

    private static async Task<List<AppEntry>> QueryStartAppsAsync()
    {
        var psi = new ProcessStartInfo
        {
            FileName = "powershell.exe",
            Arguments = "-NoProfile -NonInteractive -Command \"Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress\"",
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
        };

        using var proc = Process.Start(psi)
            ?? throw new InvalidOperationException("Failed to start powershell.exe for Get-StartApps");

        var outputTask = proc.StandardOutput.ReadToEndAsync();
        var errorTask = proc.StandardError.ReadToEndAsync();

        await proc.WaitForExitAsync().ConfigureAwait(false);
        var stdout = await outputTask.ConfigureAwait(false);
        var stderr = await errorTask.ConfigureAwait(false);

        if (proc.ExitCode != 0)
        {
            throw new InvalidOperationException($"Get-StartApps failed (exit {proc.ExitCode}): {stderr.Trim()}");
        }

        if (string.IsNullOrWhiteSpace(stdout))
            return [];

        using var doc = JsonDocument.Parse(stdout);
        var list = new List<AppEntry>();

        if (doc.RootElement.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in doc.RootElement.EnumerateArray())
            {
                AddIfValid(list, item);
            }
        }
        else if (doc.RootElement.ValueKind == JsonValueKind.Object)
        {
            AddIfValid(list, doc.RootElement);
        }

        return list
            .GroupBy(a => $"{a.Name}|{a.AppId}", StringComparer.OrdinalIgnoreCase)
            .Select(g => g.First())
            .OrderBy(a => a.Name, StringComparer.OrdinalIgnoreCase)
            .ToList();
    }

    private static void AddIfValid(List<AppEntry> list, JsonElement el)
    {
        var name = el.TryGetProperty("Name", out var n) ? n.GetString()?.Trim() : null;
        var appId = el.TryGetProperty("AppID", out var id) ? id.GetString()?.Trim() : null;
        if (string.IsNullOrWhiteSpace(name) || string.IsNullOrWhiteSpace(appId)) return;

        bool isUwp = appId.Contains('!') && !appId.EndsWith(".exe", StringComparison.OrdinalIgnoreCase);
        list.Add(new AppEntry { Name = name, AppId = appId, IsUwp = isUwp });
    }

    public AppEntry? FindBestMatch(string query)
    {
        if (string.IsNullOrWhiteSpace(query)) return null;
        var q = Normalize(query);
        var candidates = ExpandAliases(q);

        List<AppEntry> snapshot;
        lock (_lock) snapshot = _apps.ToList();

        // 1. Exact name match (including alias exact match)
        foreach (var c in candidates)
        {
            var exact = snapshot.FirstOrDefault(a => Normalize(a.Name) == c);
            if (exact is not null) return exact;
        }

        // 2. Prefix match (prefer UWP/shorter clean name on tie)
        foreach (var c in candidates)
        {
            var prefix = snapshot
                .Where(a => Normalize(a.Name).StartsWith(c, StringComparison.Ordinal))
                .OrderByDescending(a => a.IsUwp && c == "whatsapp")
                .ThenBy(a => a.Name.Length)
                .FirstOrDefault();
            if (prefix is not null) return prefix;
        }

        // 3. Token / substring match on Name or AppID
        foreach (var c in candidates)
        {
            var sub = snapshot
                .Where(a => Normalize(a.Name).Contains(c, StringComparison.Ordinal)
                         || Normalize(a.AppId).Contains(c, StringComparison.Ordinal))
                .OrderBy(a => a.Name.Length)
                .FirstOrDefault();
            if (sub is not null) return sub;
        }

        return null;
    }

    public static IReadOnlyList<string> ExpandAliases(string normalizedQuery)
    {
        var result = new List<string> { normalizedQuery };
        if (Aliases.TryGetValue(normalizedQuery, out var extra))
        {
            foreach (var alias in extra)
            {
                var n = Normalize(alias);
                if (!result.Contains(n, StringComparer.Ordinal))
                    result.Add(n);
            }
        }
        return result;
    }

    public static string Normalize(string input)
    {
        var s = input.Trim().ToLowerInvariant();
        if (s.EndsWith(".exe", StringComparison.Ordinal))
            s = s[..^4];
        return string.Join(' ', s.Split(' ', StringSplitOptions.RemoveEmptyEntries));
    }
}
