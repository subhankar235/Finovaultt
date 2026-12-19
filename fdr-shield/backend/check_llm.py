with open('app/services/llm_service.py', 'r') as f:
    print(f.read()[:500])
print("---")
with open('app/services/llm_service.py', 'r') as f:
    content = f.read()
print("Has rag_context:", "rag_context" in content)
print("Has generate_command_chat_reply:", "generate_command_chat_reply" in content)
print("Has generate_grounded_reply:", "generate_grounded_reply" in content)
