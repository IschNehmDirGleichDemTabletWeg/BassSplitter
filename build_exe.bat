@echo off
rem Builds dist\BassSplitter.exe in its own Python environment
setlocal
cd /d "%~dp0"

if not exist ".build-venv\Scripts\python.exe" (
    python -m venv .build-venv || goto :failed
)
set PY=.build-venv\Scripts\python.exe

"%PY%" -m pip install -r requirements.txt pyinstaller || goto :failed
"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed --name BassSplitter --icon bass_splitter.ico --add-data "bass_splitter.ico;." bass_splitter_gui.py || goto :failed

if not exist "dist\config.json" if exist "config.json" copy "config.json" "dist\config.json" >nul

echo.
echo Done: %~dp0dist\BassSplitter.exe
pause
exit /b 0

:failed
echo.
echo Build failed, see the messages above.
pause
exit /b 1
