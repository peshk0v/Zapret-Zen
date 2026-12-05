@echo off
rem Zapret-Zen dev run: bootstrap окружения (.venv + зависимости) и запуск
rem с Rust-ядром (PyO3 + sidecar); при отсутствии ядро собирается.
rem Флаги: -Auto, -Reinstall, -Rebuild, -Console, -PythonCore, -RebuildRust.
rem Подробности: scripts\dev_run.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\dev_run.ps1" %*
exit /b %errorlevel%
