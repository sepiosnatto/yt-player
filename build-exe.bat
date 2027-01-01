@echo off
rem YT-player exe build (Windows). ASCII only: old cmd/cp932 safe.
rem Produces yt_player-windows-x64.zip (full) and yt_player-update.zip.
setlocal
cd /d "%~dp0"

echo [1/3] Installing dependencies (Python 3.12)...
py -3.12 -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :fail

echo [2/3] Fetching libmpv-2.dll (skipped if present)...
py -3.12 tools\fetch_libmpv.py
if errorlevel 1 goto :fail

echo [3/3] Building exe and release zips...
py -3.12 tools\build_release.py
if errorlevel 1 goto :fail

echo.
echo Done: yt_player-windows-x64.zip / yt_player-update.zip
echo Try dist\yt_player\yt_player.exe first.
exit /b 0

:fail
echo.
echo Build failed. See the messages above.
exit /b 1
