@echo off
rem 双击打包。默认使用 PATH 中的 python；可先 set PYTHON=路径\python.exe 指定解释器
cd /d "%~dp0"
if "%PYTHON%"=="" set PYTHON=python
"%PYTHON%" build.py
pause
