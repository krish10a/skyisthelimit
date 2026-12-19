using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Principal;
using WinSkydive.WinDriver.Models;

namespace WinSkydive.WinDriver.Core;

public sealed class ShellLauncher
{
    private readonly AppIndexer _indexer;
    private readonly WindowManager _windows;

    public ShellLauncher(AppIndexer indexer, WindowManager windows)
    {
        _indexer = indexer;
        _windows = windows;
    }

    public static bool IsElevated()
    {
        using var identity = WindowsIdentity.GetCurrent();
        var principal = new WindowsPrincipal(identity);
        return principal.IsInRole(WindowsBuiltInRole.Administrator);
    }

    public async Task<LaunchResult> LaunchOrFocusAsync(string query, int pollTimeoutMs = 4000)
    {
        var sw = Stopwatch.StartNew();
        if (string.IsNullOrWhiteSpace(query))
            throw new ArgumentException("Query cannot be empty.", nameof(query));

        var trimmed = query.Trim().Trim('"');

        // 0. Handle direct file paths, folder paths, or URLs (e.g., C:\Users\...\file.xlsx)
        if (File.Exists(trimmed) || Directory.Exists(trimmed) ||
            trimmed.StartsWith("http://", StringComparison.OrdinalIgnoreCase) ||
            trimmed.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
        {
            OpenPathOrUrl(trimmed);
            sw.Stop();
            return new LaunchResult
            {
                Status = "launched",
                Hwnd = 0,
                Title = Path.GetFileName(trimmed),
                Process = string.Empty,
                AppId = trimmed,
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        var app = _indexer.FindBestMatch(trimmed);

        // 1. Focus an already-open non-cloaked window instead of spawning duplicates.
        var existing = _windows.FindMatchingWindow(app?.Name ?? query)
            ?? (app is not null ? _windows.FindMatchingWindow(query) : null);

        if (existing is not null)
        {
            _windows.FocusWindow(existing.Hwnd);
            sw.Stop();
            return new LaunchResult
            {
                Status = "focused",
                Hwnd = existing.Hwnd,
                Title = existing.Title,
                Process = existing.Process,
                AppId = app?.AppId,
                ElapsedMs = sw.ElapsedMilliseconds,
            };
        }

        if (app is null)
            throw new InvalidOperationException($"No installed app or open window matched '{query}'.");

        // 2. Launch cleanly via Explorer shell (medium integrity + UWP/MSIX support).
        LaunchApp(app);

        // 3. Poll EnumWindows every 100 ms until the window appears (up to 4000 ms).
        var deadline = DateTime.UtcNow.AddMilliseconds(pollTimeoutMs);
        while (DateTime.UtcNow < deadline)
        {
            await Task.Delay(100).ConfigureAwait(false);
            var win = _windows.FindMatchingWindow(app.Name)
                ?? _windows.FindMatchingWindow(query);

            if (win is not null)
            {
                _windows.FocusWindow(win.Hwnd);
                sw.Stop();
                return new LaunchResult
                {
                    Status = "launched",
                    Hwnd = win.Hwnd,
                    Title = win.Title,
                    Process = win.Process,
                    AppId = app.AppId,
                    ElapsedMs = sw.ElapsedMilliseconds,
                };
            }
        }

        sw.Stop();
        return new LaunchResult
        {
            Status = "launched",
            Hwnd = 0,
            Title = app.Name,
            Process = string.Empty,
            AppId = app.AppId,
            ElapsedMs = sw.ElapsedMilliseconds,
        };
    }

    private static void OpenPathOrUrl(string target)
    {
        if (IsElevated() && TryShellExecuteViaDesktop(target, ""))
            return;

        var psi = new ProcessStartInfo
        {
            FileName = target,
            UseShellExecute = true,
        };
        Process.Start(psi);
    }

    private static void LaunchApp(AppEntry app)
    {
        var explorer = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.Windows),
            "explorer.exe");

        var target = $"shell:AppsFolder\\{app.AppId}";

        if (IsElevated())
        {
            // Never spawn user apps directly from an elevated daemon.
            // Delegate via Explorer Shell.Application COM object so child inherits medium integrity.
            if (TryShellExecuteViaDesktop(explorer, target))
                return;
        }

        var psi = new ProcessStartInfo
        {
            FileName = explorer,
            Arguments = target,
            UseShellExecute = false,
            CreateNoWindow = true,
        };
        Process.Start(psi);
    }

    private static bool TryShellExecuteViaDesktop(string fileName, string arguments)
    {
        try
        {
            var shellType = Type.GetTypeFromProgID("Shell.Application");
            if (shellType is null) return false;
            dynamic? shell = Activator.CreateInstance(shellType);
            if (shell is null) return false;
            try
            {
                shell.ShellExecute(fileName, arguments, "", "open", 1);
                return true;
            }
            finally
            {
                Marshal.ReleaseComObject(shell);
            }
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"[ShellLauncher] Desktop ShellExecute fallback failed: {ex.Message}");
            return false;
        }
    }
}
