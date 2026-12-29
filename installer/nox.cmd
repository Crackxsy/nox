@echo off
rem The `nox` command of this installed copy. Example: nox.cmd resume   /   nox.cmd pin reset
rem Python isolated (-I): no current folder, no PYTHON* variable.
setlocal
"%~dp0runtime\python.exe" -I -m nox.cli %*
exit /b %ERRORLEVEL%
