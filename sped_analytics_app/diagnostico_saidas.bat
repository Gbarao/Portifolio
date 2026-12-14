@echo off
cd /d "%~dp0"
echo Diagnostico da base de saidas (somente leitura). Feche o programa antes.
echo.
".venv\Scripts\python.exe" diagnostico_saidas.py
echo.
pause
