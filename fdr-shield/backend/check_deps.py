try:
    from google import genai
    from google.genai import types
    print("google-genai OK")
except Exception as e:
    print("google-genai NOT available:", e)
try:
    import pgvector
    print("pgvector OK")
except Exception as e:
    print("pgvector NOT available:", e)
