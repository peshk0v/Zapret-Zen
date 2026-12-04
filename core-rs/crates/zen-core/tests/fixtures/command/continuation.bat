@echo off
:: continuation fixture: a caret keeps the launch line together
rem comments are ignored
"%BIN%winws2.exe" --wf-tcp-out=80,443,%GameFilterTCP% ^
  --lua-init=@"%LUA%blobs.lua" ^
  --hostlist="%LISTS%list-general.txt"
