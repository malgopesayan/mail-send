@echo off
rem Runs the agent from source (no .exe needed). Needs Python 3.11 or 3.12 for Windows and Google Chrome.
setlocal
cd /d "%~dp0\.."
if not exist .venv-agent (
  py -3 -m venv .venv-agent || goto :fail
  call .venv-agent\Scripts\activate.bat
  python -m pip install --upgrade pip
  python -m pip install -r agent\requirements.txt || goto :fail
) else (
  call .venv-agent\Scripts\activate.bat
)
python -m agent %*
pause
exit /b 0
:fail
echo Setup failed - see the messages above.
pause
exit /b 1
