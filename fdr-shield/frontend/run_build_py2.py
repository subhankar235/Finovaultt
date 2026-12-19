import subprocess
result = subprocess.run(
    ["C:\\Python313\\python.exe", "-m", "npm", "run", "build"],
    capture_output=True,
    text=True,
    cwd=r"C:\Users\subhankar nath\Downloads\SIH26265\fdr-shield\frontend"
)
print("STDOUT:", result.stdout[-3000:] if len(result.stdout) > 3000 else result.stdout)
print("STDERR:", result.stderr[-2000:] if len(result.stderr) > 2000 else result.stderr)
print("Return code:", result.returncode)
