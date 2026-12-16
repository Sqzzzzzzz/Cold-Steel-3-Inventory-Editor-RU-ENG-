@echo off
setlocal
cd /d "%~dp0"
call tools\prepare_qt_venv.bat || goto failed
set "qt_python=.qt-preview-venv\Scripts\python.exe"
"%qt_python%" -m pip install -r requirements-qt.txt "pyinstaller>=6.10,<7" pefile || goto failed
"%qt_python%" tools\extract_tk_icon.py icons\app_icon.ico || goto failed
"%qt_python%" -m PyInstaller --noconfirm --clean --onefile --windowed --name CS3_Inventory_Editor --add-data "icons/original;icons/original" --add-data "icons/app_icon.ico;icons" --add-data "assets;assets" --icon "icons/app_icon.ico" qt_window.py || goto failed
"%qt_python%" tools\extract_tk_icon.py --verify-exe dist\CS3_Inventory_Editor.exe icons\app_icon.ico || goto failed
echo.
"%qt_python%" tools\package_release.py || goto failed
echo SUCCESS: dist\CS3_Inventory_Editor.exe
pause
exit /b 0
:failed
echo BUILD FAILED. Please send the full error log.
pause
exit /b 1
