@echo off
setlocal
cd /d "%~dp0"
echo ============================================
echo  Instalacao - Consolidacao Fiscal SPED (versao pessoal)
echo ============================================
where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
%PY% --version >nul 2>nul || (
  echo [ERRO] Python nao encontrado. Instale o Python 3.11 ou superior em https://www.python.org/downloads/
  echo        marcando a opcao "Add python.exe to PATH" e execute este arquivo novamente.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Criando ambiente virtual .venv ...
  %PY% -m venv .venv || (echo [ERRO] Falha ao criar o ambiente virtual & pause & exit /b 1)
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt || (echo [ERRO] Falha ao instalar dependencias & pause & exit /b 1)
echo Instalando janela nativa (opcional)...
".venv\Scripts\python.exe" -m pip install pywebview || echo [AVISO] pywebview nao instalado: a interface abrira no navegador.
".venv\Scripts\python.exe" -c "import webview" >nul 2>nul
if not errorlevel 1 (
  echo Criando atalho "Consolidacao Fiscal SPED Pessoal" na Area de Trabalho ^(abre sem terminal^)...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; $d=[Environment]::GetFolderPath('Desktop'); $s=$w.CreateShortcut((Join-Path $d 'Consolidacao Fiscal SPED Pessoal.lnk')); $s.TargetPath=(Join-Path '%~dp0' '.venv\Scripts\pythonw.exe'); $s.Arguments='-m app.main'; $s.WorkingDirectory='%~dp0'; $s.Description='Consolidacao Fiscal SPED - versao pessoal'; $s.Save()" || echo [AVISO] Nao foi possivel criar o atalho; use iniciar.bat.
)
echo.
echo Instalacao concluida. Abra pelo atalho "Consolidacao Fiscal SPED Pessoal" na Area de Trabalho ou por iniciar.bat.
pause
