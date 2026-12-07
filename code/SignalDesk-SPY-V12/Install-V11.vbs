Option Explicit
Dim sh, fs, root, command, result
Set sh = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
root = fs.GetParentFolderName(WScript.ScriptFullName)
command = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File " & Chr(34) & root & "\Install-V11.ps1" & Chr(34)
result = sh.Run(command, 0, True)
If result <> 0 Then MsgBox "Setup could not finish. Run INSTALL-AND-START.cmd to see the exact setup message. Keep V11 beside your working V7 folder.", 48, "SignalDesk V11"
