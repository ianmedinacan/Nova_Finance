' ============================================================
'   LANZADOR DEL ASISTENTE (sin ventana de consola)
' ============================================================
' Haz doble clic en este archivo para iniciar el robot.
' Usa pythonw.exe, así NO aparece ninguna terminal en la barra
' de tareas mientras se ejecuta.
' ============================================================
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.Run """C:\Users\ISICSA PC 04\AppData\Local\Python\bin\pythonw.exe"" main.py", 0, False
