@echo off
setlocal
cd /d "%~dp0"
call tools\prepare_qt_venv.bat || goto failed
set "qt_python=.qt-preview-venv\Scripts\python.exe"
"%qt_python%" -m pip install -r requirements-qt.txt || goto failed
"%qt_python%" qt_window.py %* || goto failed
exit /b 0
:failed
echo Qt Preview could not run. Please send the error log from this window.
pause
exit /b 1
