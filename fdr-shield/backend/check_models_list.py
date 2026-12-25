import asyncio
import sys
sys.path.insert(0, '.')
from app.core.config import get_settings
import httpx

async def test():
    settings = get_settings()
    key = settings.institution_groq_api_key
    url = settings.institution_groq_base_url.rstrip('/') + '/models'
    
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            response = await client.get(
                url,
                headers={
                    'Authorization': f'Bearer {key}',
                },
            )
            print('Status:', response.status_code)
            if response.status_code == 200:
                data = response.json()
                models = [m['id'] for m in data.get('data', [])]
                print('Available models:')
                for m in models:
                    print('  -', m)
            else:
                print('Response:', response.text[:500])
        except Exception as e:
            print('Exception:', type(e).__name__, str(e)[:200])

asyncio.run(test())
