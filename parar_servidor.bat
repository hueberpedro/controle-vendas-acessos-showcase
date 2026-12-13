@echo off
chcp 65001 >nul
rem Para o Controle de Vendas de Acessos (tarefa agendada, laco de reinicio e python). Execute como administrador.
cd /d "%~dp0"
net session >nul 2>nul || (echo Clique com o botao direito e escolha "Executar como administrador". & pause & exit /b 1)
set TAREFA=WE Controle de Vendas de Acessos

echo Parando a tarefa agendada...
schtasks /End /TN "%TAREFA%" >nul 2>nul

echo Encerrando o laco de reinicio (servidor_24h.bat)...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'cmd.exe' -and $_.CommandLine -like '*servidor_24h.bat*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"

echo Encerrando o sistema (python)...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*.exe' -and $_.CommandLine -like '*app.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"

timeout /t 2 /nobreak >nul
powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://127.0.0.1:5000/saude).StatusCode | Out-Null; exit 1 } catch { exit 0 }"
if errorlevel 1 (
  echo.
  echo ATENCAO: o sistema ainda responde. Feche o python.exe no Gerenciador de Tarefas.
) else (
  echo.
  echo Sistema parado. Seus dados em data\ e backups\ foram mantidos.
)
echo Para iniciar de novo: iniciar.bat  ou  schtasks /Run /TN "%TAREFA%"
echo Para nao iniciar mais com o Windows: schtasks /Delete /F /TN "%TAREFA%"
pause
