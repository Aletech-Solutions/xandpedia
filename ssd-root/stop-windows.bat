@echo off
docker rm -f xandpedia >nul 2>&1 && echo XandPedia stopped. || echo XandPedia was not running.
pause
