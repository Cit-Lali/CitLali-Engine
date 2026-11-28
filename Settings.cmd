@echo off
setlocal
set "citlali_settings=%~dp0My_wallpaper.py"
if not exist "%citlali_settings%" set "citlali_settings=%~dp0..\..\My_wallpaper.py"
if exist "%citlali_settings%" (
    where pythonw.exe >nul 2>nul
    if not errorlevel 1 (
        start "" pythonw.exe "%citlali_settings%" --settings
        exit /b
    )
)
start "" "%~dp0My_wallpaper.exe" --settings
