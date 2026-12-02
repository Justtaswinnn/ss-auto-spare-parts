@echo off
cd /d "%~dp0"
set "STAGE=dist_stage"
if exist "%STAGE%" rmdir /S /Q "%STAGE%"

".venv\Scripts\pyinstaller.exe" --noconfirm --windowed --distpath "%STAGE%" --name "SS Auto Spare Parts" --icon "assets\app_icon.ico" --add-data "assets;assets" --collect-all zxingcpp --collect-data certifi --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.QtWebEngineQuick --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml main.py
if errorlevel 1 exit /b 1

set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"

if "%ISCC%"=="" (
    echo ERROR: Inno Setup 6 ISCC.exe not found!
    pause
    exit /b 1
)

"%ISCC%" "/DSourceDir=dist_stage\SS Auto Spare Parts" "updater.iss"
if errorlevel 1 exit /b 1

rmdir /S /Q "%STAGE%"
echo.
echo Updater ready in installer_output\
pause
