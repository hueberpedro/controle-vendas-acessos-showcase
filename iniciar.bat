@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Controle de Vendas de Acessos - Controle de Vendas de Acessos
set PY=python
where python >nul 2>nul || set PY=py
%PY% --version >nul 2>nul || (
  echo Python nao encontrado. Instale em https://www.python.org/downloads/ marcando "Add python.exe to PATH".
  pause & exit /b 1
)
if not exist .venv (
  echo Primeira execucao: preparando o sistema, aguarde...
  %PY% -m venv .venv || (echo Falha ao criar ambiente. & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt || (echo Falha ao instalar dependencias. Verifique a internet. & pause & exit /b 1)
python app.py
echo.
echo O sistema foi encerrado. Se apareceu algum erro acima, envie a mensagem para o suporte.
pause
