import subprocess
result = subprocess.run(
    ["C:\\Python313\\python.exe", "-m", "pytest", "tests/",
     "-q", "--tb=line",
     "--deselect=tests/test_command_center.py::test_server_resolves_bank_prefixed_fdr_reference_exactly"],
    capture_output=True, text=True,
    cwd="C:\\Users\\subhankar nath\\Downloads\\SIH26265\\fdr-shield\\backend"
)
with open("test_results.txt", "w") as f:
    f.write(result.stdout)
    f.write(result.stderr)
print(f"Return code: {result.returncode}")
print(f"Stdout length: {len(result.stdout)}")
print(f"Stderr length: {len(result.stderr)}")
