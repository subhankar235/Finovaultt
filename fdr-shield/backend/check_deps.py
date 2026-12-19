try:
    from sentence_transformers import SentenceTransformer
    print("sentence-transformers OK")
except Exception as e:
    print("sentence-transformers NOT available:", e)
try:
    import pgvector
    print("pgvector OK")
except Exception as e:
    print("pgvector NOT available:", e)
