@echo off
cd /d "C:\Users\subhankar nath\Downloads\SIH26265\fdr-shield\frontend"
npm run build > build_output.txt 2>&1
echo BUILD_EXIT_CODE=%ERRORLEVEL% >> test_results.txt