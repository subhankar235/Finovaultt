import asyncio
import sys
sys.path.insert(0, '.')
from app.core.config import get_settings
import httpx

async def test():
    settings = get_settings()
    key = settings.institution_groq_api_key
    url = settings.institution_groq_base_url.rstrip('/') + '/chat/completions'
    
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
            print('Response body:', response.text[:1000])
        except Exception as e:
            print('Exception:', type(e).__name__, str(e)[:200])

asyncio.run(test())
