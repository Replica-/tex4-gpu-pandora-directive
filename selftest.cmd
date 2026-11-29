@echo off
rem Headless self-test: boot in fast mode, room route, determinism. Needs the walk1 recording.
cd /d "%~dp0src"
python selftest.py
