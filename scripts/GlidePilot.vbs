Option Explicit
Dim shell, python
Set shell = CreateObject("WScript.Shell")
python = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%\GlidePilot\venv\Scripts\pythonw.exe")
If Not CreateObject("Scripting.FileSystemObject").FileExists(python) Then
    MsgBox "Run install-windows.ps1 first.", 48, "GlidePilot"
    WScript.Quit 1
End If
shell.Run Chr(34) & python & Chr(34) & " -I -m glidepilot widget", 4, False
