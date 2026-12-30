@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONUTF8=1"
set "_COSMOS_SILENT="
set "_COSMOS_PASSTHROUGH="
set "_COSMOS_LIGHTWEIGHT="
call :inspect_cli_args %*

if not exist "%~dp0src\cosmos_mcp\__init__.py" (
    echo 检测到您直接在压缩包预览窗口内双击了脚本。请先将压缩包完整解压到桌面或任意文件夹，再进入解压后的文件夹双击运行本脚本。
    if not defined _COSMOS_SILENT pause
    exit /b 1
)

set "COSMOS_REPO_SRC=%~dp0src"
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
set "COSMOS_STATE_ROOT=%COSMOS_MCP_STATE_DIR%"
if not defined COSMOS_STATE_ROOT set "COSMOS_STATE_ROOT=%LOCALPC_MCP_STATE_DIR%"
if not defined COSMOS_STATE_ROOT set "COSMOS_STATE_ROOT=%LOCALAPPDATA%\CosmosMCP"

set "_COSMOS_CMD=panel"
if defined _COSMOS_SILENT set "_COSMOS_CMD=start"
if defined COSMOS_NO_MENU set "_COSMOS_CMD=start"

if not defined _COSMOS_PASSTHROUGH if not defined _COSMOS_SILENT (
    echo 正在启动 Cosmos MCP 本地服务与管理面板（优先使用 uv 管理环境；面板内已集成启停/更新/卸载）...
)

REM 1) 优先检查随包附带的绿色免安装解释器 python-embed\python.exe（需通过 probe_core_deps 核心包校验）
if exist "%~dp0python-embed\python.exe" (
    call :probe_core_deps "%~dp0python-embed\python.exe"
    if not errorlevel 1 (
        if defined _COSMOS_PASSTHROUGH (
            "%~dp0python-embed\python.exe" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; a=sys.argv[1:]; c=a[0].lower() if a else ''; a=(['start','--restart']+a[1:]) if c=='restart' else (['permissions','--reset-password']+a[1:]) if c=='reset-password' else a; raise SystemExit(main(a))" %*
        ) else (
            "%~dp0python-embed\python.exe" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; raise SystemExit(main(sys.argv[1:]))" %_COSMOS_CMD% --open-browser %*
        )
        goto :after_run
    )
)

REM 2) 优先检查状态目录下自包含的 python-embed\python.exe（避免瘦 .venv 硬编码外部 .pyenv 失效）
if exist "%COSMOS_STATE_ROOT%\python-embed\python.exe" (
    call :probe_core_deps "%COSMOS_STATE_ROOT%\python-embed\python.exe"
    if not errorlevel 1 (
        if defined _COSMOS_PASSTHROUGH (
            "%COSMOS_STATE_ROOT%\python-embed\python.exe" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; a=sys.argv[1:]; c=a[0].lower() if a else ''; a=(['start','--restart']+a[1:]) if c=='restart' else (['permissions','--reset-password']+a[1:]) if c=='reset-password' else a; raise SystemExit(main(a))" %*
        ) else (
            "%COSMOS_STATE_ROOT%\python-embed\python.exe" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; raise SystemExit(main(sys.argv[1:]))" %_COSMOS_CMD% --open-browser %*
        )
        goto :after_run
    )
)

REM 2b) 其次检查已初始化好的独立环境 .venv\Scripts\python.exe
if exist "%COSMOS_STATE_ROOT%\.venv\Scripts\python.exe" (
    "%COSMOS_STATE_ROOT%\.venv\Scripts\python.exe" -B -c "import sys; raise SystemExit(0 if (3,10)<=sys.version_info[:2]<=(3,14) else 1)" >nul 2>nul
    if not errorlevel 1 (
        set "COSMOS_REPO_SRC=%~dp0src"
        set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
        if defined _COSMOS_PASSTHROUGH (
            "%COSMOS_STATE_ROOT%\.venv\Scripts\python.exe" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; a=sys.argv[1:]; c=a[0].lower() if a else ''; a=(['start','--restart']+a[1:]) if c=='restart' else (['permissions','--reset-password']+a[1:]) if c=='reset-password' else a; raise SystemExit(main(a))" %*
        ) else (
            "%COSMOS_STATE_ROOT%\.venv\Scripts\python.exe" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; raise SystemExit(main(sys.argv[1:]))" %_COSMOS_CMD% --open-browser %*
        )
        goto :after_run
    )
)

set "COSMOS_UV_EXE="
set "COSMOS_PY_LAUNCHER="
set "COSMOS_PY_EXE="

REM 3) 优先探测并利用 uv 获取 Python 3.10~3.14（后续由 bootstrap.py 自动通过 uv venv / uv pip 管理独立环境）
call :find_uv
if defined COSMOS_UV_EXE (
    call :resolve_py_with_uv
    if defined COSMOS_PY_EXE goto :launch_with_py_exe
)

REM 4) 检测 py -3 启动器（严格校验真实解释器路径不含 WindowsApps 且版本 >=3.10）
for /f "delims=" %%L in ('where py 2^>nul') do (
    if not defined COSMOS_PY_LAUNCHER call :probe_py_launcher "%%~fL"
)
if defined COSMOS_PY_LAUNCHER (
    if defined _COSMOS_PASSTHROUGH (
        "%COSMOS_PY_LAUNCHER%" -3 -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; a=sys.argv[1:]; c=a[0].lower() if a else ''; a=(['start','--restart']+a[1:]) if c=='restart' else (['permissions','--reset-password']+a[1:]) if c=='reset-password' else a; raise SystemExit(main(a))" %*
    ) else (
        "%COSMOS_PY_LAUNCHER%" -3 -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; raise SystemExit(main(sys.argv[1:]))" %_COSMOS_CMD% --open-browser %*
    )
    goto :after_run
)

REM 5a) 扫描 PATH 中的 python（跳过 Microsoft\WindowsApps 假空壳，避免退出码 9009 或弹微软商店）
for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined COSMOS_PY_EXE call :probe_candidate "%%~fP"
)

REM 5b) 自动扫描本机常见真实 Python 安装位置（官方安装包、Conda、uv）
if not defined COSMOS_PY_EXE (
    for %%V in (313 312 311 310 314) do (
        if not defined COSMOS_PY_EXE if defined LOCALAPPDATA call :probe_candidate "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
        if not defined COSMOS_PY_EXE if defined ProgramFiles call :probe_candidate "%ProgramFiles%\Python%%V\python.exe"
        if not defined COSMOS_PY_EXE call :probe_candidate "C:\Python%%V\python.exe"
    )
)
if not defined COSMOS_PY_EXE if defined USERPROFILE call :probe_candidate "%USERPROFILE%\anaconda3\python.exe"
if not defined COSMOS_PY_EXE if defined USERPROFILE call :probe_candidate "%USERPROFILE%\miniconda3\python.exe"
if not defined COSMOS_PY_EXE call :probe_candidate "C:\ProgramData\anaconda3\python.exe"
if not defined COSMOS_PY_EXE call :probe_candidate "C:\ProgramData\miniconda3\python.exe"
if not defined COSMOS_PY_EXE if defined APPDATA (
    if exist "%APPDATA%\uv\python" (
        for /d %%D in ("%APPDATA%\uv\python\cpython-3.1*") do (
            if not defined COSMOS_PY_EXE call :probe_candidate "%%~fD\python.exe"
        )
    )
)
if not defined COSMOS_PY_EXE if defined LOCALAPPDATA (
    if exist "%LOCALAPPDATA%\uv\python" (
        for /d %%D in ("%LOCALAPPDATA%\uv\python\cpython-3.1*") do (
            if not defined COSMOS_PY_EXE call :probe_candidate "%%~fD\python.exe"
        )
    )
)

REM 6) 既无 uv 也无可用 Python 时，打印官方下载地址并询问是否自动安装 uv
if not defined COSMOS_PY_EXE goto :no_python_prompt

:launch_with_py_exe
if defined _COSMOS_PASSTHROUGH (
    "%COSMOS_PY_EXE%" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; a=sys.argv[1:]; c=a[0].lower() if a else ''; a=(['start','--restart']+a[1:]) if c=='restart' else (['permissions','--reset-password']+a[1:]) if c=='reset-password' else a; raise SystemExit(main(a))" %*
) else (
    "%COSMOS_PY_EXE%" -B -c "import os,sys; p=os.environ.get('COSMOS_REPO_SRC',''); p and p not in sys.path and sys.path.insert(0,p); from cosmos_mcp.launcher.cli import main; raise SystemExit(main(sys.argv[1:]))" %_COSMOS_CMD% --open-browser %*
)
goto :after_run

:no_python_prompt
echo 未检测到 uv 或可用的真实 Python 3.10~3.14 环境（已自动跳过微软商店 WindowsApps 空壳）。
echo 优先推荐安装 uv（自动配置 Python 3.12 与依赖，极速启动）：
echo   uv 官方安装指南：https://docs.astral.sh/uv/getting-started/installation/
echo   uv GitHub 下载地址：https://github.com/astral-sh/uv/releases
if defined COSMOS_UV_EXE goto :no_python_fallback
if defined _COSMOS_SILENT goto :no_python_fallback
if "%COSMOS_NO_UV_INSTALL%"=="1" goto :no_python_fallback
set "_COSMOS_INSTALL_UV=Y"
set /p "_COSMOS_INSTALL_UV=是否立即自动下载并安装 uv 并继续启动？[Y/n] (直接回车默认 Y): "
set "_COSMOS_INSTALL_UV=%_COSMOS_INSTALL_UV: =%"
if not "%_COSMOS_INSTALL_UV%"=="" if /i not "%_COSMOS_INSTALL_UV:~0,1%"=="Y" goto :no_python_fallback
echo 正在通过官方脚本安装 uv，请稍候...
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
call :find_uv
if not defined COSMOS_UV_EXE (
    echo 自动安装 uv 未成功，请手动前往上方地址安装后重新运行本脚本。
    goto :no_python_fallback
)
echo uv 安装完成，正在通过 uv 准备 Python 3.12 运行环境并启动 Cosmos MCP...
call :resolve_py_with_uv
if defined COSMOS_PY_EXE goto :launch_with_py_exe
echo 已安装 uv，但未能自动准备 Python 3.12，请检查网络或手动执行 uv python install 3.12 后重试。

:no_python_fallback
echo 备选方式 1：前往 https://www.python.org/downloads/ 下载安装 Python 3.12，安装首屏勾选 Add Python to PATH。
echo 备选方式 2：直接下载带内置运行环境的 Cosmos MCP 完整绿色包解压后双击运行。
if not defined _COSMOS_SILENT pause
exit /b 1

:after_run
set "_COSMOS_RC=%ERRORLEVEL%"
if not "%_COSMOS_RC%"=="0" (
    if not defined _COSMOS_SILENT (
        echo 启动遇到问题，请查看上方提示信息。
        pause
    )
    exit /b %_COSMOS_RC%
)
exit /b 0

:inspect_cli_args
if defined COSMOS_NO_PAUSE set "_COSMOS_SILENT=1"
if defined LOCALPC_NO_BROWSER set "_COSMOS_SILENT=1"
if defined PYTEST_CURRENT_TEST set "_COSMOS_SILENT=1"
if "%~1"=="" exit /b 0
for %%S in (start panel stop restart status doctor permissions agent-setup reset-password uninstall setup daemon stdio identity export-identity import-identity bind-desktop vps-caddy-snippet update --stdio --help -h --version) do (
    if /i "%~1"=="%%~S" set "_COSMOS_PASSTHROUGH=1"
)
if defined _COSMOS_PASSTHROUGH if /i not "%~1"=="start" if /i not "%~1"=="panel" set "_COSMOS_SILENT=1"
if /i "%~1"=="--version" set "_COSMOS_LIGHTWEIGHT=1"
if /i "%~1"=="--help" set "_COSMOS_LIGHTWEIGHT=1"
if /i "%~1"=="-h" set "_COSMOS_LIGHTWEIGHT=1"
:inspect_cli_loop
if "%~1"=="" exit /b 0
if /i "%~1"=="--no-browser" set "_COSMOS_SILENT=1"
if /i "%~1"=="--json" set "_COSMOS_SILENT=1"
shift
goto :inspect_cli_loop

:probe_core_deps
set "_PDEP=%~1"
if not defined _PDEP exit /b 1
if not exist "%_PDEP%" exit /b 1
echo "%_PDEP%" | findstr /i /c:"\WindowsApps\" >nul
if not errorlevel 1 exit /b 1
"%_PDEP%" -B -c "import sys; raise SystemExit(0 if 'windowsapps' not in sys.executable.lower() and sys.version_info[:2]>=(3,10) and sys.version_info[:2]<=(3,14) else 1)" >nul 2>nul
if errorlevel 1 exit /b 1
"%_PDEP%" -B -c "import mcp, starlette, uvicorn, websockets, pydantic, multipart, cryptography" >nul 2>nul
if errorlevel 1 exit /b 1
exit /b 0

:probe_py_launcher
set "_PYL=%~1"
if not defined _PYL exit /b 1
if not exist "%_PYL%" exit /b 1
echo "%_PYL%" | findstr /i /c:"\WindowsApps\" >nul
if not errorlevel 1 exit /b 1
"%_PYL%" -3 -B -c "import sys; raise SystemExit(0 if 'windowsapps' not in sys.executable.lower() and sys.version_info[:2]>=(3,10) and sys.version_info[:2]<=(3,14) else 1)" >nul 2>nul
if errorlevel 1 exit /b 1
set "COSMOS_PY_LAUNCHER=%_PYL%"
exit /b 0

:probe_candidate
set "_CAND=%~1"
if not defined _CAND exit /b 1
if not exist "%_CAND%" exit /b 1
echo "%_CAND%" | findstr /i /c:"\WindowsApps\" >nul
if not errorlevel 1 exit /b 1
"%_CAND%" -B -c "import sys; raise SystemExit(0 if 'windowsapps' not in sys.executable.lower() and sys.version_info[:2]>=(3,10) and sys.version_info[:2]<=(3,14) else 1)" >nul 2>nul
if errorlevel 1 exit /b 1
set "COSMOS_PY_EXE=%_CAND%"
exit /b 0

:find_uv
set "COSMOS_UV_EXE="
for /f "delims=" %%U in ('where uv 2^>nul') do (
    if not defined COSMOS_UV_EXE if exist "%%~fU" set "COSMOS_UV_EXE=%%~fU"
)
if not defined COSMOS_UV_EXE if defined USERPROFILE if exist "%USERPROFILE%\.local\bin\uv.exe" set "COSMOS_UV_EXE=%USERPROFILE%\.local\bin\uv.exe"
if not defined COSMOS_UV_EXE if defined USERPROFILE if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "COSMOS_UV_EXE=%USERPROFILE%\.cargo\bin\uv.exe"
if not defined COSMOS_UV_EXE if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\uv\uv.exe" set "COSMOS_UV_EXE=%LOCALAPPDATA%\uv\uv.exe"
exit /b 0

:resolve_py_with_uv
if not defined COSMOS_UV_EXE exit /b 1
for /f "delims=" %%P in ('"%COSMOS_UV_EXE%" python find ">=3.10,<3.15" 2^>nul') do (
    if not defined COSMOS_PY_EXE call :probe_candidate "%%~fP"
)
if defined COSMOS_PY_EXE exit /b 0
if defined _COSMOS_LIGHTWEIGHT exit /b 1
if "%COSMOS_NO_UV_INSTALL%"=="1" exit /b 1
if defined _COSMOS_SILENT (
    "%COSMOS_UV_EXE%" python install 3.12 >nul 2>nul
) else (
    echo 检测到 uv，正在通过 uv 自动安装 Python 3.12...
    "%COSMOS_UV_EXE%" python install 3.12
)
for /f "delims=" %%P in ('"%COSMOS_UV_EXE%" python find 3.12 2^>nul') do (
    if not defined COSMOS_PY_EXE call :probe_candidate "%%~fP"
)
if defined COSMOS_PY_EXE exit /b 0
exit /b 1
