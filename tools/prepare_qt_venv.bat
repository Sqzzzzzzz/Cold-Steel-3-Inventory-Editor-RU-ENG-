@echo off
setlocal
cd /d "%~dp0.."
set "venv=.qt-preview-venv"
set "check_python=import sys, sysconfig; sys.exit(not (sys.implementation.name == 'cpython' and (3, 10) <= sys.version_info[:2] < (3, 15) and sys.maxsize > 2**32 and not sysconfig.get_config_var('Py_GIL_DISABLED')))"

if exist "%venv%\Scripts\python.exe" (
  "%venv%\Scripts\python.exe" -c "%check_python%" >nul 2>nul && exit /b 0
  echo The local environment uses an unavailable or unsupported Python.
  echo Rename %venv% and run this command again.
  exit /b 1
)

set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
where py >nul 2>nul && (
  for %%V in (3.12 3.13 3.11 3.10 3.14) do (
    py -%%V -c "%check_python%" >nul 2>nul && (
      py -%%V -m venv "%venv%" && exit /b 0
      exit /b 1
    )
  )
)

python -c "%check_python%" >nul 2>nul && (
  python -m venv "%venv%" && exit /b 0
  exit /b 1
)

echo Install standard 64-bit Python 3.12. The current Qt dependencies support Python 3.10 through 3.14.
exit /b 1
