import asyncio
import sys
sys.path.insert(0, '.')
from app.core.config import get_settings
import httpx

async def test():
    settings = get_settings()
    key = settings.institution_groq_api_key
    print('API Key (first 20):', key[:20] if key else 'EMPTY')
    print('API Key length:', len(key) if key else 0)
    print()
    
    # Direct httpx call to see full error
    url = settings.institution_groq_base_url.rstrip('/') + '/chat/completions'
    print('URL:', url)
    print('Model:', settings.institution_groq_model)
    print()
    
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            response = await client.post(
                url,
                json={
                    'model': settings.institution_groq_model,
                    'temperature': 0.2,
                    'max_tokens': 50,
                    'messages': [{'role': 'user', 'content': 'Hi'}]
                },
                headers={
                    'Content-Type': 'application/json',
                    'Authorization': f'Bearer {key}',
                },
            )
            print('Status:', response.status_code)
            print('Response body:', response.text[:500])
        except Exception as e:
            print('Exception:', type(e).__name__, str(e)[:200])

asyncio.run(test())
