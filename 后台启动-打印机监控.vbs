Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File """ & root & "\scripts\run.ps1"""
shell.Run cmd, 0, False
WScript.Sleep 1200
shell.Run "http://127.0.0.1:8765", 1, False
