import pathlib
import re

p = pathlib.Path('C:/Users/subhankar nath/Downloads/SIH26265/fdr-shield/frontend/src/pages/bureau/CommandCenter.jsx')
content = p.read_text(encoding='utf-8', errors='replace')

# Find StructuredToolResult function
start_pattern = r'function StructuredToolResult\(\{ step \}\) \{'
match = re.search(start_pattern, content)
if not match:
    print("Function start not found")
else:
    start_idx = match.start()
    # Find the matching closing brace by counting braces
    brace_count = 0
    end_idx = start_idx
    for i in range(start_idx, len(content)):
        if content[i] == '{':
            brace_count += 1
        elif content[i] == '}':
            brace_count -= 1
            if brace_count == 0:
                end_idx = i + 1
                break
    
    if brace_count != 0:
        print("Could not find matching closing brace")
    else:
        old_func = content[start_idx:end_idx]
        new_func = '''function StructuredToolResult({ step }) {
  const data = step?.result?.data;
  if (!data || typeof data !== 'object') return null;
  return <PremiumResponseRenderer data={data} />;
}'''
        content = content[:start_idx] + new_func + content[end_idx:]
        p.write_text(content, encoding='utf-8')
        print(f'Function replaced successfully at lines {start_idx}-{end_idx}')
