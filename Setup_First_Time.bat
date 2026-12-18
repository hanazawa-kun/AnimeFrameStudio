@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Anime Frame Studio - First-time setup

rem ============================================================
rem  First-time setup with uv and a virtual environment.
rem  Usage:
rem    Setup_First_Time.bat            standard setup (safe to rerun)
rem    Setup_First_Time.bat /recreate  delete and rebuild .venv
rem    Setup_First_Time.bat /quiet     skip the pause (used by Start_Windows.bat)
rem ============================================================

set "QUIET=0"
set "RECREATE=0"
set "UV_CMD="
set "VENV_PY=%~dp0.venv\Scripts\python.exe"

:args
if "%~1"=="" goto args_done
if /I "%~1"=="/quiet" set "QUIET=1"
if /I "%~1"=="/recreate" set "RECREATE=1"
shift
goto args
:args_done

echo ============================================================
echo  Anime Frame Studio - first-time setup (uv + venv)
echo ============================================================
echo.

rem ---- 1. uv ------------------------------------------------
call :find_uv
if defined UV_CMD goto have_uv

echo [1/4] uv was not found. Installing uv from astral.sh ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
call :find_uv
if defined UV_CMD goto have_uv
echo.
echo ERROR: Could not install uv automatically. Check your internet connection
echo or install uv manually and run this script again:
echo   winget install --id=astral-sh.uv -e
echo   https://docs.astral.sh/uv/getting-started/installation/
goto fail

:have_uv
echo [1/4] uv found:
"%UV_CMD%" --version
if errorlevel 1 goto fail

rem ---- 2. venv ----------------------------------------------
echo.
echo [2/4] Setting up the .venv virtual environment ...
if "%RECREATE%"=="1" if exist ".venv" rmdir /s /q ".venv"
if exist "%VENV_PY%" goto venv_exists
if exist ".venv" rmdir /s /q ".venv"
"%UV_CMD%" venv .venv --python ">=3.10,<3.14"
if not errorlevel 1 goto venv_done
echo Could not set up a supported Python version. Trying Python 3.12 ...
"%UV_CMD%" venv .venv --python 3.12
if errorlevel 1 goto fail
goto venv_done
:venv_exists
echo Reusing the existing .venv. Run with /recreate to rebuild it.
:venv_done
"%VENV_PY%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
  echo ERROR: The Python version in .venv is older than 3.10. Run: Setup_First_Time.bat /recreate
  goto fail
)
"%VENV_PY%" --version

rem ---- 3. dependencies -------------------------------------
echo.
echo [3/4] Installing dependencies from requirements.txt ...
"%UV_CMD%" pip install --python "%VENV_PY%" -r requirements.txt
if errorlevel 1 goto fail

rem ---- 4. verification --------------------------------------
echo.
echo [4/4] Verifying the installation ...
"%VENV_PY%" -c "import PyQt6.QtWidgets, send2trash; print('Python dependencies verified.')"
if errorlevel 1 goto fail

echo.
echo Checking for external tools on PATH:
for %%T in (ffmpeg ffprobe mpv) do call :check_tool %%T

echo.
echo ============================================================
echo  SETUP COMPLETE. Run Start_Windows.bat to open the app.
echo ============================================================
if "%QUIET%"=="0" pause
exit /b 0

:fail
echo.
echo ============================================================
echo  SETUP FAILED. See the error message above.
echo ============================================================
if "%QUIET%"=="0" pause
exit /b 1

rem ---- subroutines -------------------------------------------
:find_uv
set "UV_CMD="
for /f "delims=" %%I in ('where uv 2^>nul') do if not defined UV_CMD set "UV_CMD=%%I"
if defined UV_CMD exit /b 0
if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_CMD=%USERPROFILE%\.local\bin\uv.exe"
if defined UV_CMD exit /b 0
if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "UV_CMD=%USERPROFILE%\.cargo\bin\uv.exe"
exit /b 0

:check_tool
where %1 >nul 2>&1
if errorlevel 1 goto tool_missing
echo   [OK] %1 found
exit /b 0
:tool_missing
echo   [WARNING] %1 was not found on PATH. Install it from ffmpeg.org or mpv.io, or set its path in the Settings tab.
exit /b 0
