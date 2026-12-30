@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Stardew Local Agent - 2.7.0 Beta
set "PYTHON_EXE="
set "PYTHON_ARG="
call :find_python
if defined PYTHON_EXE goto launch
echo Python 3.10 or newer is required. Recommended: Python 3.12.
where winget.exe >nul 2>&1
if errorlevel 1 (
  echo Windows App Installer / winget was not found.
  echo Install Python 3.12 from https://www.python.org/downloads/windows/ then run again.
  goto failed
)
set /p "consent=Install official Python 3.12 using winget? [y/N]: "
if /i not "%consent%"=="y" exit /b 0
winget install --id Python.Python.3.12 --exact --source winget --accept-source-agreements --accept-package-agreements
if errorlevel 1 goto failed
call :find_python
if not defined PYTHON_EXE (
  echo Python installation finished. Reopen this file to refresh PATH.
  goto failed
)
:launch
"%PYTHON_EXE%" %PYTHON_ARG% -B install_release.py
if errorlevel 1 goto failed
exit /b 0
:find_python
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
  set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  exit /b 0
)
if exist "%ProgramFiles%\Python312\python.exe" (
  set "PYTHON_EXE=%ProgramFiles%\Python312\python.exe"
  exit /b 0
)
where py.exe >nul 2>&1
if not errorlevel 1 (
  py -0p 2>nul | findstr /r "3\.1[012345]" >nul
  if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info[:2] in [(3,10),(3,11),(3,12),(3,13),(3,14),(3,15)] else 1)" >nul 2>&1
    if not errorlevel 1 (
      set "PYTHON_EXE=py.exe"
      set "PYTHON_ARG=-3"
      exit /b 0
    )
  )
)
for /f "delims=" %%I in ('where python.exe 2^>nul ^| findstr /V /I "WindowsApps"') do (
  "%%I" -c "import sys; sys.exit(0 if sys.version_info[:2] in [(3,10),(3,11),(3,12),(3,13),(3,14),(3,15)] else 1)" >nul 2>&1
  if not errorlevel 1 (
    set "PYTHON_EXE=%%I"
    exit /b 0
  )
)
exit /b 0
:failed
echo.
set /p "ignored=Press Enter to close..."
exit /b 1
