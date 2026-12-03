@echo off
chcp 65001 > nul
echo 피루 데스크탑 HUD를 종료합니다...
taskkill /F /FI "WINDOWTITLE eq Piru Desktop HUD*" > nul 2>&1
taskkill /F /FI "IMAGENAME eq pythonw.exe" > nul 2>&1
for /f "tokens=2" %%i in ('wmic process where "CommandLine like '%%desktop_hud.py%%'" get ProcessId 2^>nul ^| findstr [0-9]') do (
    taskkill /F /PID %%i > nul 2>&1
)
echo 종료 완료!

