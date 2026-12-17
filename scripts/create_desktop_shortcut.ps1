# Creates a standardized Desktop shortcut for R36Studio (windowless pythonw + --restart)
$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonW = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"
$Launcher = Join-Path $ProjectRoot "r36studio.py"
$IconPath = Join-Path $ProjectRoot "web\assets\r36studio.ico"

if (-not (Test-Path $PythonW)) {
    throw "Ambiente virtual não encontrado em '$PythonW'. Crie a .venv primeiro."
}
if (-not (Test-Path $Launcher)) {
    throw "Arquivo principal não encontrado em '$Launcher'."
}

$DesktopDir = [Environment]::GetFolderPath("Desktop")
if (-not (Test-Path $DesktopDir)) {
    throw "Pasta da Área de Trabalho não encontrada: '$DesktopDir'."
}

$ShortcutPath = Join-Path $DesktopDir "R36Studio.lnk"
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $PythonW
$Shortcut.Arguments = "`"$Launcher`" --restart"
$Shortcut.WorkingDirectory = $ProjectRoot
$Shortcut.Description = "R36Studio — Abrir ou reiniciar o gerenciador de R36S"
if (Test-Path $IconPath) {
    $Shortcut.IconLocation = "$IconPath,0"
}
$Shortcut.Save()

Write-Output "Atalho criado com sucesso: $ShortcutPath"
Write-Output "Destino: $PythonW `"$Launcher`" --restart"
