@echo off
rem Play with the 3D view drawn on the GPU at 2x (game fillers off). Add --gpu 4 for 4x.
cd /d "%~dp0src"
python run.py --window --scale 1 --gpu 2 --gpu-only %*
