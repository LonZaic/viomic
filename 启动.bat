@echo off
chcp 65001 >nul
title PhoneCam
cd /d "%~dp0"

echo.
echo   PhoneCam - Phone as PC Webcam
echo   ==============================
echo.

python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Python not found! Install from python.org
    pause & exit /b 1
)

echo [1/2] Installing Python packages...
pip install -r requirements.txt -q 2>nul
echo       Done.

echo [2/2] Opening Windows Firewall...
netsh advfirewall firewall add rule name="PhoneCam-8080" dir=in action=allow protocol=tcp localport=8080 >nul 2>&1
netsh advfirewall firewall add rule name="PhoneCam-8443" dir=in action=allow protocol=tcp localport=8443 >nul 2>&1
echo       Done.

echo.
echo   Starting server...
echo   Keep this window open ^| Press Ctrl+C to stop
echo.

python server.py

pause
