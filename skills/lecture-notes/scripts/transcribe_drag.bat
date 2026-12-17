@echo off
chcp 65001 >nul
if "%~1"=="" (
    echo 请将一个或多个 MP3/M4A/WAV 音频文件（或文件夹）直接拖放到本图标上即可开始离线转写。
    pause
    exit /b 1
)

set "PY=python"
if defined PKU_COURSEBOX_HOME if exist "%PKU_COURSEBOX_HOME%\venv\Scripts\python.exe" set "PY=%PKU_COURSEBOX_HOME%\venv\Scripts\python.exe"

:loop
if "%~1"=="" goto done
echo ============================================================
echo 正在离线转写: %~1
echo ============================================================
"%PY%" "%~dp0transcribe.py" "%~1" --formats md,txt
shift
goto loop

:done
echo.
echo 全部处理完成！按任意键退出...
pause >nul
