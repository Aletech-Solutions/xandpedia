@echo off
rem Download the latest Wikipedia dumps and rebuild the indexes (inside the container). Optional args: --langs en pt   --date 20261101   --se askubuntu superuser unix serverfault
docker image inspect xandpedia:latest >nul 2>&1 || docker load -i "%~dp0XandPedia\image\xandpedia-image.tar"
docker rm -f xandpedia >nul 2>&1
if "%~1"=="" (set ARGS=--langs en pt --se) else (set ARGS=%*)
docker run --rm -it -v "%~dp0XandPedia\data:/data" xandpedia:latest python -m xandpedia.update --data /data %ARGS%
pause
