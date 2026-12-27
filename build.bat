@echo off
rem Build the Windows app with PyInstaller.
rem   build.bat           dist\MP3TagEditor\MP3TagEditor.exe  (folder, starts fast)
rem   build.bat onefile   dist\MP3TagEditor.exe               (one file, starts slower)
setlocal
cd /d "%~dp0"

set "MODE=%~1"
if "%MODE%"=="" set "MODE=onedir"
if /i not "%MODE%"=="onedir" if /i not "%MODE%"=="onefile" (
    echo Usage: build.bat [onedir ^| onefile]
    pause
    exit /b 1
)

set "PYINSTALLER=pyinstaller"
if exist ".venv\Scripts\pyinstaller.exe" set "PYINSTALLER=.venv\Scripts\pyinstaller.exe"

"%PYINSTALLER%" --noconfirm --%MODE% --windowed --name=MP3TagEditor main.py
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
