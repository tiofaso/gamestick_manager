@echo off
rem Creates dist\GameStickManager.exe
cd /d "%~dp0"
python -m pip install pyinstaller -r requirements.txt || goto error
python -m PyInstaller --noconfirm --onefile --windowed --name GameStickManager --add-data "wsl_agent.py;." --add-data "locale;locale" main.py || goto error
echo.
echo Done: dist\GameStickManager.exe
pause
exit /b 0
:error
echo.
echo Something went wrong. See the message above.
pause
exit /b 1
