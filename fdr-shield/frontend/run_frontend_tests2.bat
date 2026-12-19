@echo off
cd /d "C:\Users\subhankar nath\Downloads\SIH26265\fdr-shield\frontend"
"C:\Program Files\nodejs\npm.cmd" test > test_output.txt 2>&1
echo TEST_EXIT_CODE=%ERRORLEVEL% >> test_output.txt