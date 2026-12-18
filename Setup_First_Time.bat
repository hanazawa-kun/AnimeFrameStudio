@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Anime Frame Studio - Setup pertama kali

rem ============================================================
rem  Setup pertama kali memakai uv + venv.
rem  Pemakaian:
rem    Setup_First_Time.bat            setup biasa (aman dijalankan ulang)
rem    Setup_First_Time.bat /recreate  hapus .venv lalu buat ulang dari nol
rem    Setup_First_Time.bat /quiet     tanpa pause (dipakai Start_Windows.bat)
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
echo  Anime Frame Studio - setup pertama kali (uv + venv)
echo ============================================================
echo.

rem ---- 1. uv ------------------------------------------------
call :find_uv
if defined UV_CMD goto have_uv

echo [1/4] uv belum terpasang. Memasang uv dari astral.sh ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
call :find_uv
if defined UV_CMD goto have_uv
echo.
echo GAGAL: uv tidak bisa dipasang otomatis. Periksa koneksi internet,
echo atau pasang manual lalu jalankan file ini lagi:
echo   winget install --id=astral-sh.uv -e
echo   https://docs.astral.sh/uv/getting-started/installation/
goto fail

:have_uv
echo [1/4] uv ditemukan:
"%UV_CMD%" --version
if errorlevel 1 goto fail

rem ---- 2. venv ----------------------------------------------
echo.
echo [2/4] Menyiapkan virtual environment .venv ...
if "%RECREATE%"=="1" if exist ".venv" rmdir /s /q ".venv"
if exist "%VENV_PY%" goto venv_exists
if exist ".venv" rmdir /s /q ".venv"
"%UV_CMD%" venv .venv --python ">=3.10,<3.14"
if not errorlevel 1 goto venv_done
echo Rentang versi Python gagal dipenuhi, mencoba Python 3.12 ...
"%UV_CMD%" venv .venv --python 3.12
if errorlevel 1 goto fail
goto venv_done
:venv_exists
echo .venv sudah ada dan dipakai ulang. Gunakan /recreate untuk membuat ulang.
:venv_done
"%VENV_PY%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
  echo GAGAL: Python di .venv lebih lama dari 3.10. Jalankan: Setup_First_Time.bat /recreate
  goto fail
)
"%VENV_PY%" --version

rem ---- 3. dependensi ----------------------------------------
echo.
echo [3/4] Memasang dependensi dari requirements.txt ...
"%UV_CMD%" pip install --python "%VENV_PY%" -r requirements.txt
if errorlevel 1 goto fail

rem ---- 4. verifikasi ----------------------------------------
echo.
echo [4/4] Memverifikasi instalasi ...
"%VENV_PY%" -c "import PyQt6.QtWidgets, send2trash; print('Dependensi Python OK')"
if errorlevel 1 goto fail

echo.
echo Memeriksa alat eksternal di PATH:
for %%T in (ffmpeg ffprobe mpv) do call :check_tool %%T

echo.
echo ============================================================
echo  SETUP SELESAI. Jalankan Start_Windows.bat untuk membuka aplikasi.
echo ============================================================
if "%QUIET%"=="0" pause
exit /b 0

:fail
echo.
echo ============================================================
echo  SETUP GAGAL. Baca pesan error di atas.
echo ============================================================
if "%QUIET%"=="0" pause
exit /b 1

rem ---- subrutin ---------------------------------------------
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
echo   [OK] %1 ditemukan
exit /b 0
:tool_missing
echo   [PERINGATAN] %1 tidak ada di PATH. Pasang dari ffmpeg.org / mpv.io, atau isi lokasinya di tab Settings.
exit /b 0
