@echo off
chcp 65001 >nul
title Perde
cd /d "%~dp0"
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% --version >nul 2>nul
if errorlevel 1 goto nopython
where node >nul 2>nul
if errorlevel 1 echo Uyari: Node.js bulunamadi, bazi videolar inmeyebilir. Adres: nodejs.org
if exist "lib\yt_dlp" if exist "lib\imageio_ffmpeg" goto run
echo Ilk acilis: gerekli araclar indiriliyor, yaklasik 42 MB. Biraz surebilir.
%PY% -m pip install --disable-pip-version-check --upgrade --only-binary=:all: --target lib yt-dlp yt-dlp-ejs imageio-ffmpeg
if errorlevel 1 goto failed
:run
%PY% perde.py %*
if errorlevel 1 pause
exit /b
:nopython
echo Python bulunamadi. python.org adresinden kurup yeniden dene.
pause
exit /b 1
:failed
echo Araclar indirilemedi. Internet baglantini kontrol edip yeniden dene.
pause
exit /b 1
