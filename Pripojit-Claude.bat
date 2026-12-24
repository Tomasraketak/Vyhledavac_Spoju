@echo off
rem Pripoji Vyhledavac spoju ke Claude Desktop a Claude Code na tomto pocitaci.
rem Soubor je schvalne jen v ASCII (bez hacku a carek), viz Vyhledavac.bat.
setlocal EnableExtensions
title Pripojeni ke Claudovi
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYC=%~dp0.venv\Scripts\python.exe"

echo.
echo   Pripojuji Vyhledavac spoju ke Claudovi
echo   ======================================
echo.

if not exist "%PYC%" goto chybi
if not exist "%~dp0.venv\.instalace-hotova" goto chybi

chcp 65001 >nul
"%PYC%" -m vyhledavac.mcp --install
echo.
pause
exit /b

:chybi
echo   Program jeste neni nainstalovany.
echo   Spustte nejdriv Vyhledavac.bat, pockejte, az se otevre, a pak znovu tohle.
echo.
pause
exit /b 1
