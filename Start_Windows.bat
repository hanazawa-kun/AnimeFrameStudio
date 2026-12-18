@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto check_deps
echo Virtual environment not found. Running first-time setup ...
call "%~dp0Setup_First_Time.bat" /quiet
if errorlevel 1 goto fail

:check_deps
".venv\Scripts\python.exe" -c "import PyQt6, send2trash" >nul 2>&1
if not errorlevel 1 goto run
echo Some dependencies could not be imported. Running setup again ...
call "%~dp0Setup_First_Time.bat" /quiet
if errorlevel 1 goto fail

:run
".venv\Scripts\python.exe" studio.py
if errorlevel 1 goto fail
exit /b 0

:fail
echo.
echo The app could not start. See the error message above.
echo If the virtual environment is damaged, run Setup_First_Time.bat /recreate.
pause
exit /b 1
