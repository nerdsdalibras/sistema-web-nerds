@echo off
cd /d "%~dp0"
title SISTEMA CONTROLE FINANCEIRO

echo.
echo  ====================================
echo   SISTEMA CONTROLE FINANCEIRO
echo  ====================================
echo.

REM Instala dependencias se necessario
pip install -r requirements.txt -q

echo  Iniciando servidor...
echo  Acesse: http://localhost:5000
echo.
echo  Para parar: feche esta janela ou Ctrl+C
echo.

python app.py

pause
