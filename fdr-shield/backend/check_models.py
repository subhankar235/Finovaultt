import asyncio
import sys
sys.path.insert(0, '.')
from app.core.config import get_settings
from app.services.institution_llm_service import request_institution_llm

async def test():
    settings = get_settings()
    # Try different models
    models_to_try = [
        'llama-3.1-8b-instant',
        'llama-3.1-70b-versatile',
        'gemma2-9b-it',
        'mixtral-8x7b-32768',
    ]
    
    for model in models_to_try:
        print(f'\nTesting model: {model}')
        try:
            import httpx
            settings.institution_groq_model = model
            content, provider, error = await request_institution_llm(settings, {
                'temperature': 0.2,
                'max_tokens': 50,
                'messages': [{'role': 'user', 'content': 'Hi'}]
            })
            if content:
                print(f'  SUCCESS! Response: {content[:80]}')
                break
            else:
                print(f'  FAILED: {error}')
        except Exception as e:
            print(f'  EXCEPTION: {type(e).__name__}: {str(e)[:100]}')

asyncio.run(test())
