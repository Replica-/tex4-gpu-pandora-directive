@echo off
rem Launch Tex Murphy: The Pandora Directive in the emulated DOS/4GW environment.
cd /d "%~dp0src"
python run.py --window --scale 2 %*
