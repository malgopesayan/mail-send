@echo off
rem Builds "JobMailer Agent.exe" (needs Python 3.11 or 3.12 for Windows from python.org). Run from anywhere.
setlocal
cd /d "%~dp0\.."
if not exist .venv-agent (
  py -3 -m venv .venv-agent || goto :fail
)
call .venv-agent\Scripts\activate.bat || goto :fail
python -m pip install --upgrade pip || goto :fail
python -m pip install -r agent\requirements.txt pyinstaller || goto :fail
pyinstaller agent\JobMailerAgent.spec --noconfirm --distpath agent\dist --workpath agent\build || goto :fail
echo.
echo Done:  agent\dist\JobMailer Agent.exe
pause
exit /b 0
:fail
echo.
echo Build failed - see the messages above.
pause
exit /b 1
