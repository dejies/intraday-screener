# Desktop and Start-menu icons that open the screener like an app (launch.py): it starts the screener in a
# minimised console window if it isn't running, then opens the dashboard in its own window (no address bar).
#
#   scripts\install_shortcuts.bat                      desktop + Start menu "Intraday Screener"
#   scripts\install_shortcuts.bat -Startup             also start the screener when you log in to Windows
#   scripts\install_shortcuts.bat -AppArgs "--universe nse"   arguments for app.py (default: saved settings)
#   scripts\install_shortcuts.bat -Remove              remove them again
param([switch]$Startup, [switch]$Remove, [string]$AppArgs = "")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$launch = Join-Path $root "launch.py"
$icon = Join-Path $root "static\icons\app.ico"
$name = "Intraday Screener.lnk"
$places = @{
  "Desktop"    = [Environment]::GetFolderPath("Desktop")
  "Start menu" = [Environment]::GetFolderPath("Programs")
}
$startupDir = [Environment]::GetFolderPath("Startup")

if ($Remove) {
  foreach ($dir in @($places.Values + $startupDir)) {
    $p = Join-Path $dir $name
    if (Test-Path $p) { Remove-Item $p; Write-Host "Removed $p" }
  }
  exit 0
}
if (-not (Test-Path $pythonw)) { Write-Host "Run scripts\setup.bat first (no .venv\Scripts\pythonw.exe)."; exit 1 }

$shell = New-Object -ComObject WScript.Shell
function New-Shortcut([string]$path, [string]$arguments, [string]$what) {
  $s = $shell.CreateShortcut($path)
  $s.TargetPath = $pythonw
  $s.Arguments = $arguments.Trim()
  $s.WorkingDirectory = $root
  $s.IconLocation = "$icon,0"
  $s.Description = $what
  $s.Save()
  Write-Host "Created $path"
}
$open = "`"$launch`" $AppArgs"
foreach ($place in $places.GetEnumerator()) {
  New-Shortcut (Join-Path $place.Value $name) $open "Open the Intraday Screener (starts it if it isn't running)"
}
if ($Startup) {
  New-Shortcut (Join-Path $startupDir $name) "`"$launch`" --no-window $AppArgs" "Start the Intraday Screener at logon"
}
Write-Host ""
Write-Host "Double-click 'Intraday Screener' on the desktop or in the Start menu. To keep it on the taskbar, open it,"
Write-Host "then right-click its taskbar icon and choose 'Pin to taskbar'."
