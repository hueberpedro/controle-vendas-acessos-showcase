@echo off
rem Inicia o sistema sem pausas (usado pela tarefa agendada). Registra saida em servidor.log
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv
  call .venv\Scripts\activate.bat
  pip install -q -r requirements.txt
) else (
  call .venv\Scripts\activate.bat
)
:loop
python app.py >> servidor.log 2>&1
rem se o sistema cair, espera 10 s e sobe de novo
timeout /t 10 /nobreak >nul
goto loop
