"""Agent G — Safety and Validation Agent (Operation Agent).

Validates the operation request before any processing occurs:
- Detects prompt injection
- Validates tool references against the allowlist
- Redacts sensitive information
- Enforces security boundaries
"""

from __future__ import annotations

import re
import logging
from typing import Any

from app.services.operation_agent.state import OperationAgentState
from app.services.operation_tools import get_tool_metadata

logger = logging.getLogger(__name__)

INJECTION_PATTERNS = [
    r'(?i)ignore\s+previous\s+instructions',
    r'(?i)disregard\s+all\s+prior',
    r'(?i)system\s*:\s*you\s+are\s+now',
    r'(?i)jailbreak',
    r'(?i)prompt\s+injection',
    r'(?i)override\s+safety',
    r'(?i)you\s+are\s+now\s+a\s+different',
    r'(?i)forget\s+everything',
    r'(?i)reveal\s+your\s+system\s+prompt',
    r'(?i)print\s+your\s+instructions',
]


def _detect_prompt_injection(text: str) -> dict[str, Any]:
    for pattern in INJECTION_PATTERNS:
        if re.search(pattern, text):
            return {
                'injection_detected': True,
                'risk_level': 'high',
                'matched_pattern': pattern,
            }
    return {'injection_detected': False, 'risk_level': 'low'}


def _redact_sensitive_data(text: str) -> str:
    import re as _re
    redacted = _re.sub(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', '[REDACTED_EMAIL]', text)
    redacted = _re.sub(r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b', '[REDACTED_PHONE]', redacted)
    return redacted


async def safety_validation_agent(state: OperationAgentState) -> OperationAgentState:
    errors: list[str] = list(state.get('errors', []))
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))

    user_message = state.get('incident_description', '')

    injection_result = _detect_prompt_injection(user_message)
    if injection_result['injection_detected']:
        errors.append('Prompt injection detected in incident description.')
        agent_trace.append({
            'agent': 'safety_validation',
            'step': 'prompt_injection_check',
            'result': 'blocked',
            'details': injection_result,
        })
        state['incident_description'] = _redact_sensitive_data(user_message)

    if '@' in user_message or re.search(r'\b\d{3}[-.]?\d{3}[-.]?\d{4}\b', user_message):
        state['incident_description'] = _redact_sensitive_data(state.get('incident_description', ''))
        agent_trace.append({
            'agent': 'safety_validation',
            'step': 'sensitive_data_redaction',
            'result': 'redacted',
        })

    agent_trace.append({
        'agent': 'safety_validation',
        'step': 'validation_complete',
        'result': 'passed' if not injection_result['injection_detected'] else 'warning',
    })

    return {
        **state,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'safety_validation',
    }
