@echo off
rem Build dist\Pandora\Pandora.exe (a folder build with Python, numba, Unicorn, OpenGL inside).
cd /d "%~dp0"
rem The Python with the project's packages (set PYTHON=... to use another one).
if not defined PYTHON set PYTHON=python
rem PyInstaller empties dist\Pandora: keep the EXE's run folder (saves, settings) aside meanwhile.
if exist "dist\Pandora\run" (
  if exist "dist\_run_keep" rmdir /s /q "dist\_run_keep"
  move "dist\Pandora\run" "dist\_run_keep" >nul || exit /b 1
)
"%PYTHON%" -m PyInstaller --noconfirm --clean --onedir --noconsole ^
  --name Pandora --distpath dist --workpath build --specpath build ^
  --paths src --add-data "%~dp0src\*.py;." ^
  --collect-all unicorn --collect-all capstone --collect-all moderngl --collect-all glcontext ^
  --collect-all sounddevice --collect-all _sounddevice_data --collect-submodules numba --collect-submodules llvmlite ^
  src\pandora_main.py
set BUILD_ERR=%errorlevel%
if exist "dist\_run_keep" (
  if not exist "dist\Pandora" mkdir "dist\Pandora"
  move "dist\_run_keep" "dist\Pandora\run" >nul
)
if not "%BUILD_ERR%"=="0" exit /b 1
rem Ship the current Visual C++ runtime instead of the older copy a package brought along.
for %%f in (msvcp140.dll msvcp140_1.dll msvcp140_2.dll msvcp140_atomic_wait.dll msvcp140_codecvt_ids.dll vcruntime140.dll vcruntime140_1.dll) do (
  if exist "%SystemRoot%\System32\%%f" copy /y "%SystemRoot%\System32\%%f" "dist\Pandora\_internal\%%f" >nul
)
rem Control Flow Guard off (as in python.exe): with it, Unicorn's longjmp is killed (0xC0000409).
"%PYTHON%" src\pe_nocfg.py dist\Pandora\Pandora.exe
if errorlevel 1 exit /b 1
echo Built dist\Pandora\Pandora.exe
