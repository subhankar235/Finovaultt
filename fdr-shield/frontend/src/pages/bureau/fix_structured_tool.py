import pathlib

p = pathlib.Path('C:/Users/subhankar nath/Downloads/SIH26265/fdr-shield/frontend/src/pages/bureau/CommandCenter.jsx')
content = p.read_text(encoding='utf-8', errors='replace')
lines = content.split('\n')

# Find the function boundaries
start_line = None
end_line = None
for i, line in enumerate(lines):
    if line.strip() == 'function StructuredToolResult({ step }) {':
        start_line = i
    if start_line is not None and line.strip() == '};' and i > start_line:
        end_line = i
        break

print(f'Found function at lines {start_line+1} to {end_line+1}')

# Replace with new implementation
new_func = '''function StructuredToolResult({ step }) {
  const data = step?.result?.data;
  if (!data || typeof data !== 'object') return null;
  return <PremiumResponseRenderer data={data} />;
}'''

new_lines = lines[:start_line] + [new_func] + lines[end_line+1:]
p.write_text('\\n'.join(new_lines), encoding='utf-8')
print('Done - replaced function')
