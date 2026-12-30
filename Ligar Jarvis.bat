@echo off
rem Jarvis - versao modificada com OpenRouter
cd /d "%~dp0Jarvis" 2>nul
if errorlevel 1 goto sem_pasta
if not exist "main.py" goto sem_pasta
if exist ".venv\pronto.txt" goto ligar

set "PY="
for %%V in (315 314 313 312 311) do if not defined PY if exist "%LocalAppData%\Programs\Python\Python%%V\python.exe" set "PY=%LocalAppData%\Programs\Python\Python%%V\python.exe"
for %%V in (315 314 313 312 311) do if not defined PY if exist "%ProgramFiles%\Python%%V\python.exe" set "PY=%ProgramFiles%\Python%%V\python.exe"
if not defined PY goto sem_python

title NAO FECHE - INSTALANDO
echo.
echo  PRIMEIRA VEZ: instalando as pecas do Jarvis.
echo  Demora uns 10 minutos. Nao feche esta janela.
echo.
if not exist ".venv\Scripts\python.exe" "%PY%" -m venv .venv
.venv\Scripts\python.exe -m pip install --disable-pip-version-check --retries 10 -r pecas-windows.txt
if not errorlevel 1 goto instalado
rem Outra versao do Python pode pedir pecas diferentes
.venv\Scripts\python.exe -m pip install --disable-pip-version-check --retries 10 -r requirements.txt
if errorlevel 1 goto sem_internet
:instalado
copy /y requirements.txt ".venv\pronto.txt"

:ligar
title DEIXE ABERTA - JARVIS
echo.
echo  Ligando o Jarvis. Deixe esta janela aberta.
echo.
set "JARVIS_CLI=1"
set "JARVIS_SKIP_CLAP_GATE=1"
set "PYTHONUTF8=1"
set "GEMINI_API_KEY= "
.venv\Scripts\python.exe main.py
echo.
echo  O Jarvis foi fechado.
pause
exit /b

:sem_pasta
echo.
echo  NAO ACHEI A PASTA DO JARVIS
echo  Extraia o arquivo baixado e abra este Ligar Jarvis de dentro da pasta extraida.
echo.
pause
exit /b 1

:sem_python
echo.
echo  NAO ACHEI O PYTHON
echo  Instale o Python 3.15 pelo site python.org e abra este arquivo de novo.
echo.
pause
exit /b 1

:sem_internet
title A INSTALACAO PAROU
echo.
echo  A INSTALACAO PAROU ANTES DO FIM
echo  Confira a internet e abra este arquivo de novo. Ele continua a instalacao.
echo.
pause
exit /b 1
