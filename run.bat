@echo off
REM Lanzador de Audio Transcriber STT
cd /d "%~dp0"
python app.py
if errorlevel 1 pause
