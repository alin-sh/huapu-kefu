@echo off
chcp 65001 >nul
cd /d %~dp0
title 华谱科仪智能客服系统

set "LAN_IP=未获取到"
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do (
    set "LAN_IP=%%a"
    goto :gotip
)
:gotip
set "LAN_IP=%LAN_IP: =%"

echo ==============================================
echo  华谱科仪智能客服系统 正在启动...
echo ----------------------------------------------
echo  本机访问:   http://127.0.0.1:8766
echo  局域网访问: http://%LAN_IP%:8766
echo ----------------------------------------------
echo  [提示] 首次使用请先以管理员身份执行 防火墙放行.bat
echo  [提示] 若同事无法访问，确认双方在同一网段且已放行 8766 端口
echo  [提示] 生产部署请使用反向代理 + HTTPS，勿直接暴露 HTTP 端口
echo ==============================================
echo.

REM 检查 Python
where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 python，请先安装 Python 3.12 及以上版本，并勾选 "Add python.exe to PATH"
    pause
    exit /b 1
)

REM 检查虚拟环境，不存在则自动创建并安装依赖
if not exist ".venv\Scripts\python.exe" (
    echo [首次运行] 正在创建虚拟环境 .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败
        pause
        exit /b 1
    )
    echo [首次运行] 正在安装依赖，约需 1~3 分钟，请耐心等待...
    .venv\Scripts\python.exe -m pip install --upgrade pip >nul 2>&1
    .venv\Scripts\python.exe -m pip install -e .
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络后重试（可手动执行: .venv\Scripts\python.exe -m pip install -e .）
        pause
        exit /b 1
    )
)

REM 检查 .env 是否存在
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo [提示] 已根据 .env.example 生成 .env 配置文件。
    echo [提示] 请用记事本打开 .env，把 ZHIPU_API_KEY 改成你的智谱 API Key，然后重新运行本脚本。
    echo.
    pause
    exit /b 1
)

REM 检查 ZHIPU_API_KEY 是否已填写
findstr /b /c:"ZHIPU_API_KEY=your-zhipu-api-key-here" ".env" >nul 2>nul
if not errorlevel 1 (
    echo [错误] .env 中的 ZHIPU_API_KEY 仍是示例占位值。
    echo 请用记事本打开 .env，把 ZHIPU_API_KEY 改成你的智谱 API Key（https://open.bigmodel.cn/ 申请），然后重新运行本脚本。
    echo.
    pause
    exit /b 1
)

REM 检查 RAG 索引
if not exist "kb\data\rag_vectors.npy" (
    echo [警告] 未找到 RAG 向量索引，正在尝试构建（首次约需 2-5 分钟）...
    .venv\Scripts\python.exe scripts\build_rag_index.py
)

.venv\Scripts\python.exe -m uvicorn server:app --host 0.0.0.0 --port 8766

echo.
echo 服务已停止。
pause
