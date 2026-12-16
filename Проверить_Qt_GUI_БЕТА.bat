@echo off
setlocal
cd /d "%~dp0"
call tools\prepare_qt_venv.bat || goto failed
set "qt_python=.qt-preview-venv\Scripts\python.exe"
"%qt_python%" -m pip install -r requirements-dev.txt || goto failed
set "QT_QPA_PLATFORM=offscreen"
set "QT_QPA_FONTDIR=%SystemRoot%\Fonts"
"%qt_python%" -X faulthandler -m pytest -q -ra --ignore=tests/test_v71_game_ui.py --ignore=tests/test_v73_hud.py --ignore=tests/test_v75_hud_refinements.py || goto failed
echo All Qt and save-engine checks passed.
pause
exit /b 0
:failed
echo Tests failed. Please copy this output.
pause
exit /b 1
