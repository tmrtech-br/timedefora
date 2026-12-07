@echo off
rem Prepara um PC novo para o agente. Duplo clique. Nao pede senha de administrador.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Preparar-Pc-Novo.ps1"
if errorlevel 1 pause
