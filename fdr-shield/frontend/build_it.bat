@echo off
cd /d "C:\Users\subhankar nath\Downloads\SIH26265\fdr-shield\frontend"
"C:\Program Files\nodejs\npm.cmd" run build 2>&1 | more
echo BUILD_EXIT_CODE=%ERRORLEVEL%