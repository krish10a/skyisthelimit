namespace WinSkydive.WinDriver.Core;

/// <summary>
/// Shared Privacy Shield blacklist enforced across DxgiCapture and OcrWorker.
/// Blocks password managers, Windows credential UI, lock screens, and sensitive banking/incognito views.
/// </summary>
public static class PrivacyGuard
{
    private static readonly string[] BlockedProcesses =
    [
        "bitwarden",
        "1password",
        "keepass",
        "credentialuibroker",
        "lockapp",
        "lastpass",
        "dashlane",
        "consent",
        "logonui",
    ];

    private static readonly string[] BlockedTitleKeywords =
    [
        "bitwarden",
        "1password",
        "keepass",
        "lastpass",
        "dashlane",
        "inprivate",
        "incognito",
        "netbanking",
        "online banking",
        "credential",
    ];

    public static bool IsBlocked(string? processName, string? windowTitle = null)
    {
        if (!string.IsNullOrWhiteSpace(processName))
        {
            var p = processName.ToLowerInvariant();
            if (BlockedProcesses.Any(b => p.Contains(b, StringComparison.Ordinal)))
                return true;
        }

        if (!string.IsNullOrWhiteSpace(windowTitle))
        {
            var t = windowTitle.ToLowerInvariant();
            if (BlockedTitleKeywords.Any(b => t.Contains(b, StringComparison.Ordinal)))
                return true;
        }

        return false;
    }
}
