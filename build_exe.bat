@echo off
cd /d %~dp0
set PY=.venv\Scripts\python.exe
if not exist %PY% set PY=python

echo [1/3] Installing dependencies + PyInstaller...
%PY% -m pip install -r requirements.txt pyinstaller || goto :err

echo [2/3] Packaging RemoteDesk.exe (1-3 min)...
%PY% -m PyInstaller --noconfirm --clean --onefile --noconsole --name RemoteDesk ^
  --add-data "web;web" ^
  --collect-all windows_capture --collect-all simplejpeg ^
  --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 ^
  app.py || goto :err

echo [3/3] Copying config.json and cloudflared.exe...
if exist config.json copy /y config.json dist\ >nul
if exist cloudflared.exe copy /y cloudflared.exe dist\ >nul

echo.
echo ===== DONE: dist\RemoteDesk.exe =====
echo Copy the whole dist folder to another machine - no Python needed.
explorer dist
pause
exit /b 0

:err
echo.
echo ===== ERROR - see the messages above =====
pause
exit /b 1
