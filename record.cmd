@echo off
rem Play while recording input for deterministic replay: record.cmd NAME
cd /d "%~dp0src"
python run.py --record %1 --scale 2
