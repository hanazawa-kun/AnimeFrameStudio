@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto check_deps
echo Environment belum ada. Menjalankan setup pertama kali ...
call "%~dp0Setup_First_Time.bat" /quiet
if errorlevel 1 goto fail

:check_deps
".venv\Scripts\python.exe" -c "import PyQt6, send2trash" >nul 2>&1
if not errorlevel 1 goto run
echo Dependensi belum lengkap. Memasang ulang ...
call "%~dp0Setup_First_Time.bat" /quiet
if errorlevel 1 goto fail

:run
".venv\Scripts\python.exe" studio.py
if errorlevel 1 goto fail
exit /b 0

:fail
echo.
echo Aplikasi gagal dijalankan. Baca pesan error di atas.
echo Jalankan Setup_First_Time.bat /recreate jika environment rusak.
pause
exit /b 1
