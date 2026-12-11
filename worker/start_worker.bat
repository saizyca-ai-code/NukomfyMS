@echo off
REM NukomfyMS Worker (Windows). Runs with the ComfyUI embedded Python; no extra packages needed.
REM Default location: ComfyUI portable root (next to python_embeded). Edit the next line otherwise.
set COMFYUI_PYTHON=%~dp0..\python_embeded\python.exe

chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
"%COMFYUI_PYTHON%" -s run_worker.py run -c worker.yaml
pause
