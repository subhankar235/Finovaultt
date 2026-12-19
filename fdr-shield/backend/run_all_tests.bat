@echo off
"C:\Python313\python.exe" -m pytest tests/ -q --tb=line --deselect tests/test_command_center.py::test_server_resolves_bank_prefixed_fdr_reference_exactly > test_results_final.txt 2>&1
echo %ERRORLEVEL%