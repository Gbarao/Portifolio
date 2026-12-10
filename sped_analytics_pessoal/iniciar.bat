@echo off
rem Abre o programa SEM janela de terminal: usa pythonw.exe (Python sem console) quando a janela nativa
rem (pywebview) esta instalada. Sem pywebview o programa abre no navegador e o terminal precisa ficar aberto.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Ambiente nao instalado. Executando instalar.bat ...
  call instalar.bat
)
if exist ".venv\Scripts\pythonw.exe" (
  ".venv\Scripts\python.exe" -c "import webview" >nul 2>nul
  if not errorlevel 1 (
    start "" ".venv\Scripts\pythonw.exe" -m app.main %*
    exit /b 0
  )
)
".venv\Scripts\python.exe" -m app.main %*
if errorlevel 1 pause
