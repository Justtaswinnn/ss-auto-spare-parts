@echo off
cd /d "%~dp0"
set "STORE_DATA=dist\SS Auto Spare Parts\store_data"
set "BACKUP_TMP=_store_data_preserve"
if exist "%STORE_DATA%" (
    xcopy "%STORE_DATA%" "%BACKUP_TMP%\" /E /I /Y >nul
)
".venv\Scripts\pyinstaller.exe" --noconfirm --windowed --name "SS Auto Spare Parts" --icon "assets\app_icon.ico" --add-data "assets;assets" --collect-all zxingcpp --collect-data certifi --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.QtWebEngineQuick --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml main.py
if exist "%BACKUP_TMP%" (
    xcopy "%BACKUP_TMP%" "%STORE_DATA%\" /E /I /Y >nul
    rmdir /S /Q "%BACKUP_TMP%"
)
echo.
echo Build finished! Launch SS Auto Spare Parts.lnk or dist\SS Auto Spare Parts\SS Auto Spare Parts.exe
pause
