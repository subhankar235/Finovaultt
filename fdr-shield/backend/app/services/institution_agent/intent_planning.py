"""Agent 2 — Intent and Planning Agent.

Responsibilities:
- Interpret natural-language requests
- Identify the relevant FDR or institution reference
- Extract required parameters
- Resolve ambiguous references
- Detect missing information
- Identify dependencies between operations
- Create a structured execution plan
- Determine whether the request is read-only or action-oriented
"""

from __future__ import annotations

import re
import logging
from typing import Any

from app.services.institution_agent.state import InstitutionAssistantState

logger = logging.getLogger(__name__)

# Intent patterns mapped to likely tools
INTENT_PATTERNS = [
    {
        'intent': 'get_case_state',
        'patterns': [
            r'(?i)(status|state|case|condition)\s+(of\s+)?(fdr|deposit)',
            r'(?i)what\s+is\s+(the\s+)?(status|state)\s+of',
            r'(?i)fdr[-_ ]?[A-Za-z0-9-]+\s+(status|state)',
        ],
        'tools': ['get_case_state'],
        'read_only': True,
    },
    {
        'intent': 'search_institution_fdrs',
        'patterns': [
            r'(?i)(show|list|find|search)\s+(my\s+)?(fdrs|deposits|all)',
            r'(?i)all\s+my\s+fdrs',
            r'(?i)my\s+institution\s+fdrs',
        ],
        'tools': ['search_institution_fdrs'],
        'read_only': True,
    },
    {
        'intent': 'list_required_actions',
        'patterns': [
            r'(?i)(what|which)\s+(do\s+)?(i\s+)?need\s+to\s+do',
            r'(?i)required\s+actions',
            r'(?i)actions?\s+required',
            r'(?i)what\s+actions?\s+(do\s+)?(i\s+)?need',
        ],
        'tools': ['list_required_actions'],
        'read_only': True,
    },
    {
        'intent': 'get_deadlines',
        'patterns': [
            r'(?i)deadline',
            r'(?i)due\s+date',
            r'(?i)when\s+.*\s+expire',
            r'(?i)maturity\s+date',
            r'(?i)upcoming\s+deadline',
        ],
        'tools': ['get_deadlines'],
        'read_only': True,
    },
    {
        'intent': 'explain_discrepancy',
        'patterns': [
            r'(?i)discrepanc',
            r'(?i)mismatch',
            r'(?i)why\s+.*\s+(flag|discrep|mismatch)',
            r'(?i)why\s+was\s+.*\s+flagged',
        ],
        'tools': ['explain_discrepancy'],
        'read_only': True,
    },
    {
        'intent': 'get_renewal_requirements',
        'patterns': [
            r'(?i)renewal\s+requirement',
            r'(?i)how\s+to\s+renew',
            r'(?i)renew\s+policy',
        ],
        'tools': ['get_renewal_requirements'],
        'read_only': True,
    },
    {
        'intent': 'get_release_requirements',
        'patterns': [
            r'(?i)release\s+requirement',
            r'(?i)refund\s+requirement',
            r'(?i)how\s+to\s+release',
        ],
        'tools': ['get_release_requirements'],
        'read_only': True,
    },
    {
        'intent': 'submit_correction',
        'patterns': [
            r'(?i)submit\s+correction',
            r'(?i)correct\s+fdr',
            r'(?i)fix\s+fdr',
        ],
        'tools': ['submit_correction'],
        'read_only': False,
    },
    {
        'intent': 'request_renewal',
        'patterns': [
            r'(?i)request\s+renewal',
            r'(?i)renew\s+my\s+fdr',
            r'(?i)renewal\s+request',
        ],
        'tools': ['request_renewal'],
        'read_only': False,
    },
    {
        'intent': 'create_release_request',
        'patterns': [
            r'(?i)create\s+release',
            r'(?i)request\s+release',
            r'(?i)release\s+request',
        ],
        'tools': ['create_release_request'],
        'read_only': False,
    },
    {
        'intent': 'get_fdr_timeline',
        'patterns': [
            r'(?i)timeline',
            r'(?i)history\s+of\s+fdr',
            r'(?i)fdr\s+history',
        ],
        'tools': ['get_fdr_timeline'],
        'read_only': True,
    },
    {
        'intent': 'get_institution_profile',
        'patterns': [
            r'(?i)my\s+institution',
            r'(?i)institution\s+profile',
            r'(?i)profile',
        ],
        'tools': ['get_institution_profile'],
        'read_only': True,
    },
    {
        'intent': 'get_conversation_history',
        'patterns': [
            r'(?i)conversation\s+history',
            r'(?i)previous\s+messages',
            r'(?i)chat\s+history',
        ],
        'tools': ['get_conversation_history'],
        'read_only': True,
    },
    {
        'intent': 'get_notifications',
        'patterns': [
            r'(?i)notifications?',
            r'(?i)alerts?',
        ],
        'tools': ['get_notifications'],
        'read_only': True,
    },
    {
        'intent': 'get_user_preferences',
        'patterns': [
            r'(?i)my\s+preferences',
            r'(?i)user\s+preferences',
        ],
        'tools': ['get_user_preferences'],
        'read_only': True,
    },
]


def _extract_fdr_ref(text: str) -> str | None:
    """Extract an FDR reference from text."""
    match = re.search(r'\bFDR[-_ ]?[A-Za-z0-9-]+\b', text, re.I)
    if match:
        return re.sub(r'\s+', '', match.group(0)).replace('_', '-')
    return None


async def intent_planning_agent(state: InstitutionAssistantState) -> InstitutionAssistantState:
    """Intent and Planning Agent.

    Interprets the user's natural-language request and creates a
    structured execution plan.
    """
    agent_trace: list[dict[str, Any]] = list(state.get('agent_trace', []))
    errors: list[str] = list(state.get('errors', []))

    user_message = state.get('user_message', '')

    # 1. Match intent against patterns
    matched_intent = None
    matched_tools = []
    read_only = True

    for pattern_def in INTENT_PATTERNS:
        for pat in pattern_def['patterns']:
            if re.search(pat, user_message):
                matched_intent = pattern_def['intent']
                matched_tools = pattern_def['tools']
                read_only = pattern_def['read_only']
                break
        if matched_intent:
            break

    # 2. Extract FDR reference
    fdr_ref = state.get('fdr_ref') or _extract_fdr_ref(user_message)

    # 3. Detect missing information
    missing_info: list[str] = []

    if matched_intent in {'get_case_state', 'explain_discrepancy', 'get_fdr_timeline',
                          'get_fdr_document_summary', 'get_correction_request',
                          'get_fdr_risk_summary', 'get_fdr_trust_summary',
                          'submit_correction', 'request_renewal', 'create_release_request',
                          'upload_corrected_document', 'resubmit_case',
                          'download_case_report'}:
        if not fdr_ref:
            missing_info.append('fdr_ref')

    if matched_intent == 'submit_correction':
        if not re.search(r'(?i)reason|because|due to', user_message):
            missing_info.append('reason')

    if matched_intent == 'request_renewal':
        if not re.search(r'(?i)new.*fdr|replacement|number', user_message):
            missing_info.append('new_fdr_number')

    # 4. Build execution plan
    plan = {
        'intent': matched_intent or 'general_guidance',
        'tools': matched_tools,
        'read_only': read_only,
        'requires_confirmation': not read_only,
        'fdr_ref': fdr_ref,
        'missing_information': missing_info,
    }

    agent_trace.append({
        'agent': 'intent_planning',
        'step': 'intent_detected',
        'result': matched_intent or 'general_guidance',
        'tools': matched_tools,
        'read_only': read_only,
    })

    return {
        **state,
        'intent': {
            'name': matched_intent or 'general_guidance',
            'tools': matched_tools,
            'read_only': read_only,
        },
        'resolved_references': {'fdr_ref': fdr_ref} if fdr_ref else {},
        'missing_information': missing_info,
        'execution_plan': plan,
        'errors': errors,
        'agent_trace': agent_trace,
        'current_agent': 'intent_planning',
    }
