@echo off
rem 一键：建虚拟环境 -> 装依赖 -> 执行下载脚本（透传所有参数）
rem   run.bat --list-only --end 2025-09-30
rem   run.bat -f universe.csv --start 2018-01-01 --end 2025-09-30
rem   run.bat sh --limit 5 --start 2020-01-01 --end 2025-09-30   （只下上证）
setlocal
cd /d "%~dp0"

set "SCRIPT=download.py"
set "ARGS=%*"
if /I "%~1"=="sh" (
  set "SCRIPT=download_sh.py"
  rem %* 始终是全部原始参数，必须手动去掉第一个 sh
  for /f "tokens=1,*" %%a in ("%*") do set "ARGS=%%b"
)

if not exist .venv (
  echo == 创建虚拟环境 ==
  python -m venv .venv
)
call .venv\Scripts\activate.bat

python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt

python %SCRIPT% %ARGS%
endlocal
