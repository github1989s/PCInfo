@echo off
setlocal EnableExtensions
title PC Info - hardware and software report
cd /d "%~dp0"
chcp 65001 >nul 2>&1
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"

if exist "%~dp0pcinfo.py" goto :have_files
echo.
echo  Please EXTRACT the zip first (right-click the zip, then Extract All),
echo  then double-click Run-Windows.bat inside the extracted folder.
echo.
pause
exit /b 1

:have_files
rem ---- Ask for administrator rights (needed for RAM slots, serials, disk health) ----
if /i "%~1"=="elevated" goto :find_python
net session >nul 2>&1
if not errorlevel 1 goto :find_python
echo Asking for administrator rights to read full details...
echo Click "Yes". If you click "No", the scan still runs with fewer details.
set "SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Start-Process -FilePath $env:SELF -ArgumentList 'elevated' -Verb RunAs -ErrorAction Stop; exit 0 } catch { exit 1 }"
if not errorlevel 1 exit /b 0
echo Continuing without administrator rights.

:find_python
rem ---- 1) Python already installed on this PC? Use it, nothing to install. ----
rem      (The fake "python" that only opens the Microsoft Store is skipped automatically.)
py -3 -c "import sys; assert sys.version_info >= (3, 7)" >nul 2>&1
if not errorlevel 1 (
    set PY=py -3
    echo Using the Python already installed on this PC.
    goto :run
)
python -c "import sys; assert sys.version_info >= (3, 7)" >nul 2>&1
if not errorlevel 1 (
    set PY=python
    echo Using the Python already installed on this PC.
    goto :run
)

rem ---- 2) Not installed: use the portable Python included in this folder. ----
rem      Nothing is installed on Windows and no internet is needed.
set "ARCH=amd64"
if /i "%PROCESSOR_ARCHITECTURE%"=="ARM64" set "ARCH=arm64"
if /i "%PROCESSOR_ARCHITECTURE%"=="x86" if not defined PROCESSOR_ARCHITEW6432 set "ARCH=win32"

call :try_bundled %ARCH%
if defined PY goto :run
rem fallback: 32-bit Python runs on every Windows PC
call :try_bundled win32
if defined PY goto :run

echo.
echo  The portable Python in the "python" folder could not start.
echo  Make sure you extracted the WHOLE zip, and that antivirus did not
echo  remove files from the "python" folder. Then try again.
pause
exit /b 1

:try_bundled
set "CAND=%~dp0python\%~1\python.exe"
if not exist "%CAND%" exit /b 0
"%CAND%" -c "import sys" >nul 2>&1
if errorlevel 1 exit /b 0
set PY="%CAND%"
echo Python is not installed on this PC - using the portable Python included in this folder.
exit /b 0

:run
echo.
echo Scanning this PC... (this can take 1-2 minutes)
echo.
%PY% "%~dp0pcinfo.py" --html "%~dp0PC-Report-%COMPUTERNAME%.html" --json "%~dp0PC-Report-%COMPUTERNAME%.json" --open
echo.
echo ============================================================
echo  Done. Your report is saved in this folder:
echo    PC-Report-%COMPUTERNAME%.html  (opened in your browser)
echo    PC-Report-%COMPUTERNAME%.json
echo ============================================================
pause
