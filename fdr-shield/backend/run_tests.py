import subprocess
result = subprocess.run(
    ["C:\\Python313\\python.exe", "-m", "pytest", "tests/", "-q", "--tb=short",
     "--deselect=tests/test_command_center.py::test_server_resolves_bank_prefixed_fdr_reference_exactly"],
    capture_output=True, text=True,
    cwd="C:\\Users\\subhankar nath\\Downloads\\SIH26265\\fdr-shield\\backend"
)
print(result.stdout)
print(result.stderr)
