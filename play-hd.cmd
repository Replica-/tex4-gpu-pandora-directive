@echo off
rem Play with the 3D view rendered at 2x (sharper, slower).
cd /d "%~dp0src"
python run.py --window --scale 1 --render-scale 2 %*
