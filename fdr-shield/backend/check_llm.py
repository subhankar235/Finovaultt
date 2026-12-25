import asyncio
import sys
sys.path.insert(0, '.')
from app.core.config import get_settings
from app.services.institution_llm_service import institution_llm_providers, request_institution_llm

async def test():
    settings = get_settings()
    print('=== INSTITUTIONAL AI CONFIG CHECK ===')
    print('INSTITUTION_AI_ENABLED:', settings.institution_ai_enabled)
    print('INSTITUTION_GROQ_API_KEY set:', bool(settings.institution_groq_api_key))
    print('INSTITUTION_GROQ_MODEL:', settings.institution_groq_model)
    print('INSTITUTION_GROQ_BASE_URL:', settings.institution_groq_base_url)
    print()
    providers = institution_llm_providers(settings)
    print('Providers count:', len(providers))
    if providers:
        for p in providers:
            print('  Provider:', p[0], '| URL:', p[1][:50], '| Model:', p[3])
    else:
        print('  NO PROVIDERS CONFIGURED - LLM will not work!')
        print('  Reason: Missing API key, model, or base URL')
    print()
    
    if providers:
        print('Testing actual LLM call...')
        try:
            content, provider, error = await request_institution_llm(settings, {
                'temperature': 0.2,
                'max_tokens': 100,
                'messages': [{'role': 'user', 'content': 'Say hello in 5 words'}]
            })
            if content:
                print('SUCCESS! LLM response:', content[:100])
            else:
                print('FAILED! Error:', error)
        except Exception as e:
            print('EXCEPTION:', type(e).__name__, str(e)[:200])

asyncio.run(test())
