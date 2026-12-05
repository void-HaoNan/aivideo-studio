@echo off
setlocal EnableExtensions
title 视频信息提取台 - 一键停止

set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "STOP=%ROOT%packaging\stop_server.py"
set "LOG=%ROOT%logs\app.log"

echo.
echo  ============================================================
echo    视频信息提取台 - 一键停止
echo  ============================================================
echo.

REM ---- 1) 检查虚拟环境解释器与停止脚本 ----
if not exist "%PY%" (
    echo  [错误] 未找到项目虚拟环境解释器：
    echo         %PY%
    echo  可改用系统 Python 执行：
    echo         python "%STOP%"
    echo.
    pause
    exit /b 1
)
if not exist "%STOP%" (
    echo  [错误] 未找到停止脚本：
    echo         %STOP%
    echo  请确认项目文件完整，未删除 packaging\stop_server.py。
    echo.
    pause
    exit /b 1
)

REM ---- 2) 安全停止：stop_server.py 只认 runtime.json 的 PID，
REM         校验命令行确属本项目 run_server.py 后才终止进程树 ----
"%PY%" "%STOP%" %*
set "RC=%ERRORLEVEL%"

echo.
if not "%RC%"=="0" (
    echo  [错误] 停止失败，退出码：%RC%
    echo  请确认进程身份后重试，或查看日志：
    echo         %LOG%
) else (
    echo  [完成] 视频信息提取台已停止。
)
echo.
pause
exit /b %RC%
