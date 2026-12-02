@echo off
chcp 65001 >nul
setlocal
title Time de Fora - Agente do console
cd /d "%~dp0"

set "PY="
if exist "..\backend\.venv\Scripts\python.exe" set "PY=..\backend\.venv\Scripts\python.exe"
if not defined PY if exist "..\agent-venv\Scripts\python.exe" set "PY=..\agent-venv\Scripts\python.exe"
if not defined PY if exist "agent-venv\Scripts\python.exe" set "PY=agent-venv\Scripts\python.exe"
if not defined PY set "PY=python"

if not exist "config.json" (
    echo.
    echo ERRO: Arquivo config.json nao encontrado nesta pasta.
    echo Proximo passo: copie config.example.json para config.json, cole os tokens do painel ou rode instalar.ps1.
    echo.
    pause
    exit /b 1
)

echo ============================================================
echo   Time de Fora - Agente do console
echo   Nao feche esta janela enquanto o PC estiver atendendo.
echo ============================================================
echo.

"%PY%" -m consoleagent
if errorlevel 1 (
    echo.
    echo O agente foi encerrado com erro.
    echo Proximo passo: leia o aviso acima ou envie logs\agent-tecnico.log ao suporte.
    echo.
    pause
    exit /b 1
)
