' Hidden launcher for Task Scheduler task Aodink-Services (at logon, no console).
Dim shell, fso, here, cmd, arg
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & fso.BuildPath(here, "start-aodink.ps1") & """"
For Each arg In WScript.Arguments
    cmd = cmd & " """ & Replace(arg, """", """""") & """"
Next
WScript.Quit shell.Run(cmd, 0, True)
