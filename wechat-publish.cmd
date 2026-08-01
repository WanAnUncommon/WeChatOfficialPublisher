@echo off
setlocal

set "PROJECT_DIR=%~dp0"
set "PROJECT_PYTHON=%PROJECT_DIR%.venv\Scripts\python.exe"

if not exist "%PROJECT_PYTHON%" (
    echo [ERROR] Project virtual environment not found: "%PROJECT_PYTHON%" 1>&2
    echo Run these commands in "%PROJECT_DIR%": 1>&2
    echo   python -m venv .venv 1>&2
    echo   .\.venv\Scripts\python.exe -m pip install -e . 1>&2
    exit /b 1
)

"%PROJECT_PYTHON%" -m wechat_publisher %*
exit /b %ERRORLEVEL%
