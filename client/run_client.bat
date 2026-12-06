@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 优先使用已打包的 exe（自带 Python 运行时与 Tkinter）
if exist "..\output\release\DXA-Client.exe" (
  start "" "..\output\release\DXA-Client.exe"
  exit /b 0
)
rem 否则从源码启动，但必须挑一个带 Tkinter 的解释器
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import tkinter" >nul 2>nul
  if not errorlevel 1 (
    py -3 dxa_client.py
    goto :eof
  )
)
python -c "import tkinter" >nul 2>nul
if not errorlevel 1 (
  python dxa_client.py
  goto :eof
)
echo 未找到带 Tkinter 的 Python 解释器。
echo 请安装官方 Python 3.10+（勾选 tcl/tk 组件），或直接运行 output\release\DXA-Client.exe。
pause
