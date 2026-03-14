@echo off
title World Population Analyzer v2.0

echo ======================================================
echo   WORLD POPULATION ANALYZER v2.0 - Enterprise Edition
echo   C++ Core Engine + Python API + Live World Bank Data
echo ======================================================
echo.

cd /d "%~dp0"

:: Check Python
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found. Install from https://python.org
    echo         Make sure to check "Add to PATH" during install.
    pause
    exit /b 1
)

:: Check C++ compiler (MSVC via VS Build Tools)
where cl >nul 2>&1
if errorlevel 1 (
    echo [WARNING] MSVC compiler not found in PATH.
    echo           If you have Visual Studio, run from "Developer Command Prompt".
    echo           Checking for pre-built engine...
)

:: Check if .pyd already exists
if exist pop_core*.pyd (
    echo [1/2] C++ Engine already compiled. Skipping rebuild.
    goto START_SERVER
)

echo [1/2] Compiling C++ Core Engine...
python setup.py build_ext --inplace
if errorlevel 1 (
    echo [WARNING] C++ compilation failed. Server will run in Python fallback mode.
    echo           Install Visual C++ Build Tools: https://visualstudio.microsoft.com/visual-cpp-build-tools/
) else (
    echo       OK C++ Engine compiled successfully
)

:START_SERVER
echo.
echo [2/2] Starting API Server on http://localhost:8765
echo       Press Ctrl+C to stop.
echo.

:: Open browser after short delay (in background)
start "" cmd /c "timeout /t 2 >nul && start http://localhost:8765"

python server.py

pause
