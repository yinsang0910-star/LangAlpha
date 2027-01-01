' Hidden launcher for Task Scheduler task Aodink-Autopilot-HK / -US (no console).
' Launch with: wscript.exe //B //Nologo run-autopilot.vbs [args...]
' Waits for the cycle so Task Scheduler sees its exit code and overlap is prevented.
Dim shell, fso, here, cmd, innerCmd, arg
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
innerCmd = """" & fso.BuildPath(here, "run-autopilot.cmd") & """"
For Each arg In WScript.Arguments
    innerCmd = innerCmd & " """ & Replace(arg, """", """""") & """"
Next
cmd = "cmd.exe /d /c """ & innerCmd & """"
Dim rc
rc = shell.Run(cmd, 0, True)
WScript.Quit rc
