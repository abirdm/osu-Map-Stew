@echo off
setlocal
rem Portable launcher: no hardcoded python / workspace paths.
rem Python resolution order: %OSU_STEW_PYTHON% > py -3 > python
rem Data dir: pass --data-dir <dir> through to serve_studio.py (or set
rem OSU_STEW_DATA_DIR); without it the scripts fall back to the legacy
rem workspace layout relative to this file (%~dp0..\..).
set "PYEXE="
set "PYARGS="
if defined OSU_STEW_PYTHON (
  if exist "%OSU_STEW_PYTHON%" (
    set "PYEXE=%OSU_STEW_PYTHON%"
  ) else (
    echo [studio] OSU_STEW_PYTHON not found: %OSU_STEW_PYTHON%
  )
)
if not defined PYEXE (
  where py >nul 2>nul
  if not errorlevel 1 (
    set "PYEXE=py"
    set "PYARGS=-3"
  )
)
if not defined PYEXE (
  where python >nul 2>nul
  if not errorlevel 1 set "PYEXE=python"
)
if not defined PYEXE (
  echo [studio] python not found: set OSU_STEW_PYTHON or install py / python
  pause
  exit /b 1
)
rem Probe the candidate: the WindowsApps "python" alias can be a non-functional
rem Microsoft Store stub. If the candidate is "py -3" and fails, probe "python"
rem once more before giving up.
"%PYEXE%" %PYARGS% -c "import sys" >nul 2>nul
if errorlevel 1 (
  if "%PYEXE%"=="py" (
    where python >nul 2>nul
    if not errorlevel 1 (
      set "PYEXE=python"
      set "PYARGS="
      python -c "import sys" >nul 2>nul
    )
  )
)
if errorlevel 1 (
  echo [studio] python candidate not functional: %PYEXE% %PYARGS%
  echo [studio] set OSU_STEW_PYTHON to a working python.exe
  pause
  exit /b 1
)
title replay studio
echo [studio] starting serve_studio.py
"%PYEXE%" %PYARGS% "%~dp0serve_studio.py" %*
set RC=%ERRORLEVEL%
echo.
echo [studio] server stopped (exit %RC%)
pause
endlocal & exit /b %RC%
