with open('llm_service.py', 'r') as f:
    lines = f.readlines()
for i, line in enumerate(lines[91:127], start=92):
    print(f'{i}:|{line.rstrip()}|')
