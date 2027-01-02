' Hidden launcher for Task Scheduler task Aodink-Prune-Runs (no console).
' Launch with: wscript.exe //B //Nologo run-prune-runs.vbs [args...]
' Waits for the cleanup so Task Scheduler sees its exit code and overlap is prevented.
Dim shell, fso, here, cmd, innerCmd, arg
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
innerCmd = """" & fso.BuildPath(here, "run-prune-runs.cmd") & """"
For Each arg In WScript.Arguments
    innerCmd = innerCmd & " """ & Replace(arg, """", """""") & """"
Next
cmd = "cmd.exe /d /c """ & innerCmd & """"
Dim rc
rc = shell.Run(cmd, 0, True)
WScript.Quit rc
