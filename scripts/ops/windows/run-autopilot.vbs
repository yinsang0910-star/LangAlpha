' Hidden launcher for Task Scheduler task Aodink-Autopilot-HK / -US (no console).
' Launch with: wscript.exe //B //Nologo run-autopilot.vbs [args...]
' Waits for the cycle so Task Scheduler sees its exit code and overlap is prevented.
Dim shell, fso, here, cmd, arg
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
cmd = "cmd.exe /c """ & fso.BuildPath(here, "run-autopilot.cmd") & """"
For Each arg In WScript.Arguments
    cmd = cmd & " """ & Replace(arg, """", """""") & """"
Next
Dim rc
rc = shell.Run(cmd, 0, True)
WScript.Quit rc
