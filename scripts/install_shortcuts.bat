@echo off
rem Desktop and Start-menu "Intraday Screener" icons that open the screener like an app (launch.py).
rem Options: -Startup (also start it at logon), -AppArgs "--universe nse", -Remove. See install_shortcuts.ps1
setlocal
cd /d "%~dp0.."
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo Run scripts\setup.bat first.
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "scripts\install_shortcuts.ps1" %*
endlocal
