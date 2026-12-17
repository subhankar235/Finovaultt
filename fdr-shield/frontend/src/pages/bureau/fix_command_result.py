import pathlib

p = pathlib.Path('C:/Users/subhankar nath/Downloads/SIH26265/fdr-shield/frontend/src/pages/bureau/CommandResult.jsx')
content = p.read_text(encoding='utf-8', errors='replace')
lines = content.split('\n')

# Find the StructuredToolResult function
start_idx = None
end_idx = None
for i, line in enumerate(lines):
    if 'function StructuredToolResult({ step }) {' in line:
        start_idx = i
    if start_idx is not None:
        stripped = line.strip()
        if stripped == '});':
            end_idx = i
            break

if start_idx is None:
    print("Function start not found")
elif end_idx is None:
    print("Function end not found")
    for i in range(start_idx, min(start_idx + 50, len(lines))):
        print(f'{i}: {repr(lines[i])}')
else:
    print(f'Found function at lines {start_idx+1}-{end_idx+1}')
    new_func = '''function StructuredToolResult({ step }) {
  const data = step?.result?.data;
  if (!data || typeof data !== 'object') return null;
  return <PremiumResponseRenderer data={data} />;
}'''
    lines[start_idx:end_idx+1] = [new_func]
    p.write_text('\\n'.join(lines), encoding='utf-8')
    print(f'Replaced lines {start_idx+1}-{end_idx+1} successfully')
