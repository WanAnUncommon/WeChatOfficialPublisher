@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem Find a Python installation that can create the project environment.
where py.exe >nul 2>nul
if not errorlevel 1 (
    set "PYTHON=py -3"
) else (
    where python.exe >nul 2>nul
    if errorlevel 1 (
        echo 未找到 Python。请先安装 Python 3.11 或更高版本，并启用 Tkinter。
        pause
        exit /b 1
    )
    set "PYTHON=python"
)

if not exist ".venv\Scripts\python.exe" (
    echo 正在首次准备运行环境，请稍候...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto setup_failed

    where uv.exe >nul 2>nul
    if not errorlevel 1 (
        uv sync --locked
    ) else (
        .venv\Scripts\python.exe -m pip install -e .
    )
    if errorlevel 1 goto setup_failed
)

rem Use python.exe so startup errors remain visible in the console.
"%~dp0.venv\Scripts\python.exe" "%~dp0启动微信文章助手.pyw"
if errorlevel 1 goto launch_failed
exit /b 0

:launch_failed
echo 助手启动失败。请记录上方错误信息。
pause
exit /b 1

:setup_failed
echo 环境准备失败。请检查网络和 Python 安装后重试。
pause
exit /b 1
