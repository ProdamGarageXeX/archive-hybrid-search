@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    set "archive_python=.venv\Scripts\python.exe"
) else if exist "local\checkenv\Scripts\python.exe" (
    set "archive_python=local\checkenv\Scripts\python.exe"
) else goto setup
"%archive_python%" run.py %*
exit /b %errorlevel%

:setup
echo Create the Windows environment first. From this folder, run:
echo   py -3.12 -m venv .venv
echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
echo   .venv\Scripts\python.exe scripts\fetch_model.py
exit /b 1
