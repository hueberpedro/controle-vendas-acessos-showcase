@echo off
chcp 65001 >nul
rem EXECUTE COMO ADMINISTRADOR, no PC servidor, com a pasta em um disco LOCAL (ex.: C:\WE\Controle).
cd /d "%~dp0"
net session >nul 2>nul || (echo Clique com o botao direito e escolha "Executar como administrador". & pause & exit /b 1)
echo %~dp0 | findstr /b "\\\\" >nul && (echo ERRO: esta pasta e de rede. Copie o sistema para um disco LOCAL do servidor, por exemplo C:\WE\Controle, e rode de la. & pause & exit /b 1)
schtasks /Create /F /TN "WE Controle de Vendas de Acessos" /TR "\"%~dp0servidor_24h.bat\"" /SC ONSTART /RU SYSTEM /RL HIGHEST
netsh advfirewall firewall add rule name="WE Controle de Vendas (5000)" dir=in action=allow protocol=TCP localport=5000 profile=private
schtasks /Run /TN "WE Controle de Vendas de Acessos"
echo.
echo Pronto. O sistema inicia sozinho com o Windows. Teste em http://localhost:5000/saude
echo Para parar: schtasks /End /TN "WE Controle de Vendas de Acessos"  (e feche python.exe no Gerenciador de Tarefas)
echo Para remover: schtasks /Delete /F /TN "WE Controle de Vendas de Acessos"
pause
