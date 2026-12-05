@echo off
setlocal EnableExtensions EnableDelayedExpansion
title 视频信息提取台 - 一键启动

set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "ENTRY=%ROOT%packaging\desktop_launcher.py"
set "REQ=%ROOT%requirements.lock.txt"

echo.
echo  ============================================================
echo    视频信息提取台 - 一键启动
echo  ============================================================
echo.

REM ---- 1) 检查虚拟环境 ----
if not exist "%PY%" (
    echo  [错误] 未找到项目虚拟环境：
    echo         %PY%
    echo.
    echo  修复方法：在本项目打开命令行后执行
    echo    python -m venv .venv
    echo    .venv\Scripts\python.exe -m ensurepip --upgrade
    echo    .venv\Scripts\python.exe -m pip install -r requirements.lock.txt
    echo.
    echo  如果使用 uv 创建虚拟环境（uv venv .venv），它默认不带 pip，
    echo  上面的 ensurepip 步骤不能省略。
    echo.
    pause
    exit /b 1
)

REM ---- 2) 检查统一启动入口 ----
if not exist "%ENTRY%" (
    echo  [错误] 未找到启动入口文件：
    echo         %ENTRY%
    echo  请确认 packaging\desktop_launcher.py 未被删除或改名。
    echo.
    pause
    exit /b 1
)

REM ---- 3) 检查核心依赖 ----
"%PY%" -c "import uvicorn, fastapi" >nul 2>&1
if not errorlevel 1 goto deps_ready

echo  [错误] 虚拟环境缺少核心依赖 uvicorn / fastapi。
echo.
echo  修复方法：在项目根目录执行
call :ensure_pip
if errorlevel 1 (
    echo.
    pause
    exit /b 1
)
echo    "%PY%" -m pip install -r "%REQ%"
echo.
pause
exit /b 1

:deps_ready
REM ---- 3b) 检查外部命令（源码模式仍需系统 ffmpeg；打包版已随包携带）----
set "MISSING="
where ffmpeg >nul 2>&1 || set "MISSING=!MISSING! ffmpeg"
where ffprobe >nul 2>&1 || set "MISSING=!MISSING! ffprobe"
where curl >nul 2>&1 || set "MISSING=!MISSING! curl"
if defined MISSING (
    echo  [提醒] 未找到外部命令：!MISSING!
    echo         这些命令供下载/处理视频使用；服务仍可启动，但外部视频会失败。
    echo         请安装后加入系统 PATH。
    echo.
)

REM ---- 4) 启动统一桌面入口 ----
REM      端口选择、/healthz 与 service=video-asr 校验、启动窗、浏览器单次打开和托盘均由启动器负责。
echo  [信息] 正在启动视频信息提取台，请稍候...
echo  [信息] 启动状态会显示在原生启动窗中；服务就绪后自动打开浏览器。
echo.
"%PY%" "%ENTRY%"
set "RC=%ERRORLEVEL%"

echo.
if not "%RC%"=="0" (
    echo  [错误] 服务异常退出，退出码：%RC%
    echo  请查看日志：%ROOT%logs\app.log
    echo  常见原因：端口被占用、配置错误、依赖版本不匹配。
    echo  排查命令： "%PY%" "%ENTRY%"
) else (
    echo  [信息] 服务已正常停止。
)
echo.
pause
exit /b %RC%

REM ---- 子过程：优先使用已有 pip，缺 pip 时先 ensurepip ----
:ensure_pip
"%PY%" -m pip --version >nul 2>&1
if not errorlevel 1 exit /b 0
echo    "%PY%" -m ensurepip --upgrade
"%PY%" -m ensurepip --upgrade
if errorlevel 1 (
    echo  [错误] ensurepip 执行失败，请删除 .venv 后重新创建虚拟环境。
    exit /b 1
)
exit /b 0
