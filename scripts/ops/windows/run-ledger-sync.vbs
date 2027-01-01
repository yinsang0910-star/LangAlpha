' Hidden launcher for Task Scheduler task Aodink-Ledger-Sync (no console).
' Launch with: wscript.exe //B //Nologo run-ledger-sync.vbs [args...]
' Waits for the sync so Task Scheduler sees its exit code and overlap is prevented.
Dim shell, fso, here, cmd, arg
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
cmd = "cmd.exe /c """ & fso.BuildPath(here, "run-ledger-sync.cmd") & """"
For Each arg In WScript.Arguments
    cmd = cmd & " """ & Replace(arg, """", """""") & """"
Next
Dim rc
rc = shell.Run(cmd, 0, True)
WScript.Quit rc
