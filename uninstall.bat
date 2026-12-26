@echo off
chcp 65001 >nul
set "DST=%APPDATA%\Adobe\CEP\extensions\com.dsh.prsubtitle"
if exist "%DST%" (
  cmd /c rmdir "%DST%"
  echo Removed: %DST%
) else (
  echo Not installed: %DST%
)
pause
