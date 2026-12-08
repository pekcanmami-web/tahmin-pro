@echo off
chcp 65001 >nul
title Tahmin Pro
cd /d "%~dp0"

rem ---- Python bul ----
set "PY="
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if "%PY%"=="" (
    python --version >nul 2>&1
    if not errorlevel 1 set "PY=python"
)
if "%PY%"=="" (
    echo [HATA] Python bulunamadi.
    echo Python kurulumunu https://www.python.org/downloads/ adresinden yap.
    echo Kurulumda "Add python.exe to PATH" kutucugunu isaretle.
    pause
    exit /b 1
)
echo Python bulundu: %PY%

rem ---- Kutuphaneler (hepsi kuruluysa atla) ----
%PY% -c "import pandas, numpy, requests, dotenv, openai, openpyxl, xlrd, tzdata, tkinter" >nul 2>&1
if errorlevel 1 (
    echo Eksik kutuphaneler kuruluyor, bu sadece ilk seferde olur...
    %PY% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [HATA] Kutuphaneler kurulamadi. Internet baglantisini kontrol et.
        pause
        exit /b 1
    )
)

rem ---- .env dosyasi yoksa sablondan olustur ----
if not exist ".env" (
    if exist ".env.example" copy /y ".env.example" ".env" >nul
)
if not exist ".env" (
    echo [HATA] .env olusturulamadi.
    pause
    exit /b 1
)

rem ---- En az bir LLM anahtari dolu mu? ----
set "HASKEY="
findstr /r /c:"^NVIDIA_API_KEY=.." ".env" >nul 2>&1
if not errorlevel 1 set "HASKEY=1"
findstr /r /c:"^GROQ_API_KEY=.." ".env" >nul 2>&1
if not errorlevel 1 set "HASKEY=1"
if "%HASKEY%"=="" (
    echo [BILGI] .env acildi. NVIDIA_API_KEY veya GROQ_API_KEY satirina anahtarini yaz, kaydet.
    notepad ".env"
    echo Kaydettikten sonra run.bat dosyasini tekrar calistir.
    pause
    exit /b 0
)

rem ---- Uygulama ----
%PY% tahmin_pro.py
if errorlevel 1 (
    echo.
    echo [HATA] Uygulama hata ile kapandi. Yukaridaki mesaja bak.
    pause
)
exit /b 0
