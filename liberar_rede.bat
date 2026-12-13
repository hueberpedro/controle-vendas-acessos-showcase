@echo off
chcp 65001 >nul
title Liberar acesso em rede - Controle de Vendas de Acessos
net session >nul 2>&1 || (
  echo Execute este arquivo como ADMINISTRADOR: clique com o botao direito e escolha "Executar como administrador".
  pause & exit /b 1
)
set PORTA=5000
if not "%APP_PORT%"=="" set PORTA=%APP_PORT%
netsh advfirewall firewall delete rule name="Controle de Vendas de Acessos" >nul 2>&1
netsh advfirewall firewall add rule name="Controle de Vendas de Acessos" dir=in action=allow protocol=TCP localport=%PORTA% profile=private,domain
echo.
echo Porta %PORTA% liberada para a rede local (perfis Privado e Dominio).
echo Se a rede do Windows estiver como "Publica", mude para "Privada" em Configuracoes ^> Rede.
pause
