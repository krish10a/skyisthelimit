' Sky is the Limit — Zero-Terminal Silent Launcher
' Launches WinDriver (WinExe) and agent-core daemon via windowless pythonw.exe.
Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoRoot = fso.GetParentFolderName(scriptDir)

winDriverExe = repoRoot & "\win-driver\bin\Release\net9.0-windows10.0.19041.0\WinDriver.exe"
pythonwExe = repoRoot & "\agent-core\.venv\Scripts\pythonw.exe"
daemonPy = repoRoot & "\agent-core\daemon.py"

If fso.FileExists(winDriverExe) Then
    WshShell.Run """" & winDriverExe & """", 0, False
End If

WScript.Sleep 600

If fso.FileExists(pythonwExe) And fso.FileExists(daemonPy) Then
    WshShell.Run """" & pythonwExe & """ """ & daemonPy & """", 0, False
End If
