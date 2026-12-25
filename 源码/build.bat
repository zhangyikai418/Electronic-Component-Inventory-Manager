@echo off
cd /d %~dp0
set PYTHONPATH=%CD%\vendor;%PYTHONPATH%
python -m PyInstaller --noconfirm --clean --windowed --name "元器件管理系统" --paths "%CD%\vendor" --distpath "%CD%\dist" --workpath "%CD%\build" src\main.py
echo.
echo Build finished. Output: %CD%\dist\元器件管理系统\
pause
