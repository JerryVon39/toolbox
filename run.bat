@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Toolbox - Local Workbench

echo ============================================================
echo   TOOLBOX / LOCAL WORKBENCH
echo   http://127.0.0.1:5000
echo ============================================================
echo.

:: ---- Locate Python -------------------------------------------------
set "PY="
python --version >nul 2>&1 && set "PY=python"
if not defined PY (
    py -3 --version >nul 2>&1 && set "PY=py -3"
)
if not defined PY (
    echo [FAIL] Python not found.
    echo        Install Python 3.10+ from https://www.python.org/downloads/
    echo        Make sure "Add python.exe to PATH" is checked.
    pause
    exit /b 1
)
for /f "delims=" %%v in ('%PY% --version 2^>^&1') do set "PYVER=%%v"
echo [OK]   %PYVER%

:: ---- Engine checks (missing engines disable only their own tools) ---
set "MISSING="
call :check_engine ffmpeg  "audio / video"  "winget install ffmpeg"
call :check_engine pandoc  "documents"      "winget install pandoc"
call :check_engine tesseract "OCR"          "winget install tesseract"

if defined MISSING (
    echo.
    echo [WARN] Some engines are missing - related tools will be disabled in the UI.
    echo        The app still starts and shows engine status on the home page.
)

:: ---- Python packages ----------------------------------------------
echo.
echo [ .. ] Checking Python packages ...
%PY% -c "import flask, PIL, pypdf, pdfplumber, pytesseract, markdown, qrcode" >nul 2>&1
if errorlevel 1 (
    echo [WARN] Missing packages. Installing from requirements.txt ...
    %PY% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [FAIL] pip install failed. Run:
        echo        %PY% -m pip install -r requirements.txt
        pause
        exit /b 1
    )
)
%PY% -c "import flask" >nul 2>&1
if errorlevel 1 (
    echo [FAIL] Flask is not importable. Run: %PY% -m pip install -r requirements.txt
    pause
    exit /b 1
)
echo [OK]   Python packages ready

:: ---- Whisper (optional) -------------------------------------------
%PY% -c "import whisper" >nul 2>&1
if errorlevel 1 (
    echo [WARN] openai-whisper not installed - speech recognition disabled.
    echo        Install: %PY% -m pip install openai-whisper
) else (
    set "MODEL_STATUS=not cached (downloads on first use)"
    for /f "delims=" %%m in ('%PY% -c "import os; p=os.path.expanduser('~/.cache/whisper/base.pt'); print('cached' if os.path.exists(p) else 'missing')" 2^>nul') do set "MODEL_STATUS=%%m"
    echo [OK]   Whisper ready - base model: !MODEL_STATUS!
)

:: ---- Launch -------------------------------------------------------
echo.
echo ============================================================
echo   Starting server ...
echo   The browser will open automatically.
echo   Press Ctrl+C to stop.
echo ============================================================
echo.
%PY% app.py
if errorlevel 1 (
    echo.
    echo [FAIL] Server exited with an error. See messages above.
    pause
)
endlocal
exit /b 0

:: ---------------------------------------------------------------
:check_engine
where %~1 >nul 2>&1
if errorlevel 1 (
    echo [MISS] %~1  - %~2  ^( %~3 ^)
    set "MISSING=1"
) else (
    echo [OK]   %~1  - %~2
)
exit /b 0
