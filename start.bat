@echo off
setlocal
title ScreenInfo
cd /d "%~dp0"
if exist "venv\Scripts\python.exe" if exist "venv\ready.txt" goto run

echo.
echo   First start: setting up. This takes a few minutes and needs the internet.
echo.
set "PY="
for %%V in (3.13 3.12 3.14 3.11) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
  )
)
if not defined PY (
  python -c "import sys; sys.exit(sys.version_info[:2] < (3, 11))" >nul 2>nul && set "PY=python"
)
if not defined PY goto nopython

echo   Using:
%PY% --version
if exist venv rmdir /s /q venv
%PY% -m venv venv || goto failed
venv\Scripts\python.exe -m pip install --upgrade pip --quiet
venv\Scripts\python.exe -m pip install -r requirements.txt || goto failed
venv\Scripts\python.exe -m pip install "pillow-heif>=0.16" --quiet || echo   iPhone HEIC photos will not be supported on this PC. Everything else works.
echo ok> venv\ready.txt

:run
venv\Scripts\python.exe -m screeninfo %*
if errorlevel 1 goto failed
goto end

:nopython
echo   ScreenInfo needs Python 3.11 or newer. Install it with one of these, then run start.bat again:
echo.
echo      py install 3.13
echo      winget install Python.Python.3.13
echo.
pause
goto end

:failed
echo.
echo   ScreenInfo stopped. The lines above say why.
pause

:end
endlocal
