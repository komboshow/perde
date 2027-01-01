@echo off
chcp 65001 >nul
title Perde - Guncelle
cd /d "%~dp0"
echo Once acik olan Perde penceresini kapat.
pause
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% -m pip install --upgrade --only-binary=:all: --target lib yt-dlp yt-dlp-ejs
if errorlevel 1 (echo Guncellenemedi.) else (echo Guncellendi.)
pause
