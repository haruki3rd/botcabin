@echo off
setlocal EnableExtensions EnableDelayedExpansion
title BotCabin Setup
color 07

set "VERSION=1.0.0-beta.1"
set "ONLINE=BotCabin-Online-v1.0.0-beta.1-afe42f98.zip"
set "EXPECTED=afe42f98eee686b2365f401b7e5ae0c191c888605eef628ef60f97dd6afb2f91"
set "GITHUB=https://github.com/haruki3rd/botcabin/releases"
set "TMP=%TEMP%\botcabin-setup-%RANDOM%%RANDOM%"
set "ZIP=%TMP%\online.zip"
set "PKG=%TMP%\pkg"

echo.
echo  BotCabin Setup %VERSION%
echo  ========================
echo.

if /i not "%PROCESSOR_ARCHITECTURE%"=="AMD64" (
  echo  This beta installer is for Windows 10/11 x64.
  echo  For other architectures, use the offline package on GitHub.
  start "" "%GITHUB%"
  exit /b 1
)

set "PY="
for %%P in (
  "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
  "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
  "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
  "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
  "%ProgramFiles%\Python313\python.exe"
  "%ProgramFiles%\Python312\python.exe"
  "%ProgramFiles%\Python311\python.exe"
  "%ProgramFiles%\Python310\python.exe"
) do if exist "%%~P" if not defined PY set "PY=%%~P"

if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 (
    set "PV="
    for /f "tokens=2" %%V in ('python --version 2^>nul') do set "PV=%%V"
    if "!PV:~0,2!"=="3." set "PY=python"
  )
)

if not defined PY (
  echo  Python 3.10+ was not found.
  echo.
  echo  Please download the offline package from GitHub Releases.
  echo  It includes the runtime, so no system Python is needed.
  echo.
  echo  Opening: %GITHUB%
  start "" "%GITHUB%"
  exit /b 1
)

echo  Python found: %PY%
echo  Downloading the online package...
mkdir "%TMP%" >nul 2>nul

set "OK="
for %%B in (
  "https://botcabin.si/downloads"
  "https://staging.botcabin.si/downloads"
  "https://botcabin-staging.pages.dev/downloads"
) do (
  if not defined OK (
    echo   - trying %%~B
    if exist "%ZIP%" del /f /q "%ZIP%" >nul 2>nul
    where curl.exe >nul 2>nul
    if not errorlevel 1 (
      curl.exe -L --fail --proto =https --max-redirs 0 --retry 2 --connect-timeout 15 --max-time 180 -o "%ZIP%" "%%~B/%ONLINE%" >nul 2>nul
    ) else (
      powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -UseBasicParsing -Uri '%%~B/%ONLINE%' -OutFile '%ZIP%' -TimeoutSec 180; exit 0 } catch { exit 1 }"
    )
    if exist "%ZIP%" (
      set "ACTUAL="
      for /f "usebackq delims=" %%H in (`powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 -LiteralPath '%ZIP%').Hash"`) do set "ACTUAL=%%H"
      if /i "!ACTUAL!"=="%EXPECTED%" (
        set "OK=1"
      ) else (
        echo     checksum mismatch, trying next mirror...
        del /f /q "%ZIP%" >nul 2>nul
      )
    )
  )
)

if not defined OK (
  echo.
  echo  Online package download failed or checksum did not match.
  echo  Please use the offline package from GitHub Releases.
  start "" "%GITHUB%"
  exit /b 1
)

echo  Checksum OK. Extracting...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%ZIP%' -DestinationPath '%PKG%' -Force"
if not exist "%PKG%\botcabin\install.bat" (
  echo  Package is incomplete: install.bat not found.
  start "" "%GITHUB%"
  exit /b 1
)

if /i "%BOTCABIN_SETUP_DRYRUN%"=="1" (
  echo  DRYRUN_OK: download, checksum and extraction passed.
  exit /b 0
)

echo  Starting installer...
call "%PKG%\botcabin\install.bat"
exit /b %errorlevel%
