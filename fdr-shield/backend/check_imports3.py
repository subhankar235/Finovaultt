try:
    from app.services.llm_service import generate_command_chat_reply, generate_grounded_reply, generate_grounded_reply_with_source
    with open("import_check_result.txt", "w") as f:
        f.write("All LLM service imports OK\n")
except Exception as e:
    with open("import_check_result.txt", "w") as f:
        f.write(f"IMPORT ERROR: {e}\n")

try:
    from app.services.rag_service import hybrid_search, assemble_context, ingest_document
    with open("import_check_result.txt", "a") as f:
        f.write("All RAG service imports OK\n")
except Exception as e:
    with open("import_check_result.txt", "a") as f:
        f.write(f"RAG service import ERROR: {e}\n")

try:
    from app.models.rag_document import RAGDocument, RAGDocumentChunk
    with open("import_check_result.txt", "a") as f:
        f.write("RAG models import OK\n")
except Exception as e:
    with open("import_check_result.txt", "a") as f:
        f.write(f"RAG model import ERROR: {e}\n")
