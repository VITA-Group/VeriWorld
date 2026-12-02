@echo off
setlocal
if defined VIRTUAL_ENV if exist "%VIRTUAL_ENV%\Scripts\python.exe" goto active
if exist "%~dp0..\.venv\Scripts\python.exe" goto workspace
py -3.13 "%~dp0native_play.py" %*
goto done
:active
"%VIRTUAL_ENV%\Scripts\python.exe" "%~dp0native_play.py" %*
goto done
:workspace
"%~dp0..\.venv\Scripts\python.exe" "%~dp0native_play.py" %*
:done
set "launch_status=%errorlevel%"
if not "%launch_status%"=="0" pause
exit /b %launch_status%
