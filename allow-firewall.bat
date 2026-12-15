@echo off
rem Lets TVs and phones on private networks reach ScreenInfo on this PC (TCP 8770),
rem and lets TVs answer the network search (UDP 5353). Run it again with "remove" to undo.
net session >nul 2>nul
if errorlevel 1 (
  echo Windows will ask for administrator rights.
  if "%~1"=="" (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'"
  ) else (
    powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0' -ArgumentList '%~1'"
  )
  exit /b
)
netsh advfirewall firewall delete rule name="ScreenInfo" >nul 2>nul
if /i "%~1"=="remove" (
  echo The ScreenInfo firewall rules are removed.
  pause
  exit /b
)
set "NETS=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
netsh advfirewall firewall add rule name="ScreenInfo" dir=in action=allow protocol=TCP localport=8770 profile=domain,private remoteip=%NETS%
netsh advfirewall firewall add rule name="ScreenInfo" dir=in action=allow protocol=UDP localport=5353 profile=domain,private remoteip=%NETS%
echo.
echo Done. If TVs still cannot load files, check that this network is not set to Public in Windows,
echo and that your antivirus firewall also allows TCP port 8770.
pause
