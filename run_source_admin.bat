@echo off
powershell -NoProfile -Command "Start-Process pythonw -ArgumentList '\"%~dp0main.py\"' -Verb RunAs"
