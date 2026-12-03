@echo off
cd /d "%~dp0"
taskkill /F /FI "WINDOWTITLE eq Piru Desktop HUD*" > nul 2>&1
set PYTHON_EXE=pythonw
if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" (
    set PYTHON_EXE="%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
)
start "" %PYTHON_EXE% tools\desktop_hud.py
exit
