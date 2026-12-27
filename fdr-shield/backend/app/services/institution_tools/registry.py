"""Institutional AI Assistant tool registry.

Every tool available to the Institution Assistant is registered here with
structured metadata. This is the source of truth for dynamic tool discovery.

The registry is independent of the AICTE Command Center's tool catalogue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class ToolMetadata:
    """Structured metadata for a registered tool."""

    name: str
    description: str
    category: str  # 'a' | 'b' | 'c' | 'd' | 'e' | 'f'
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    required_permissions: list[str] = field(default_factory=list)
    institution_scope: bool = True  # True = tool is scoped to caller's institution
    fdr_scope: bool = False  # True = tool operates on a specific FDR
    read_only: bool = True
    confirmation_required: bool = False
    risk_level: str = 'low'  # 'low' | 'medium' | 'high'
    timeout_seconds: int = 30
    retry_policy: str = 'none'  # 'none' | 'bounded' | 'idempotent'
    idempotency_policy: str = 'none'  # 'none' | 'per_call' | 'per_user_action'
    enabled: bool = True
    available_to_institution_users: bool = True


# Category A — FDR and Case Information Tools (read-only)
TOOL_REGISTRY: dict[str, ToolMetadata] = {
    # --- Category A: FDR and Case Information ---
    'get_case_state': ToolMetadata(
        name='get_case_state',
        description='Get the current state and details of a specific FDR belonging to the caller institution.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference (e.g. FDR-1024)'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'fdr_number': {'type': 'string'},
                'bank_name': {'type': 'string'},
                'amount': {'type': 'number'},
                'maturity_date': {'type': 'string'},
                'lifecycle_state': {'type': 'string'},
                'execution_state': {'type': 'string'},
                'trust_badge': {'type': 'string'},
                'next_action': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'search_institution_fdrs': ToolMetadata(
        name='search_institution_fdrs',
        description='Search FDRs belonging to the caller institution with optional filters.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'status': {'type': 'string', 'description': 'Filter by lifecycle status'},
                'bank_name': {'type': 'string', 'description': 'Filter by bank name'},
                'min_amount': {'type': 'number', 'description': 'Minimum amount'},
                'max_amount': {'type': 'number', 'description': 'Maximum amount'},
                'limit': {'type': 'integer', 'default': 50, 'description': 'Max results'},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'total_count': {'type': 'integer'},
                'records': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'list_required_actions': ToolMetadata(
        name='list_required_actions',
        description='List all FDRs requiring action from the caller institution.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'action_count': {'type': 'integer'},
                'required_actions': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_fdr_timeline': ToolMetadata(
        name='get_fdr_timeline',
        description='Get the event timeline for a specific FDR.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'events': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_fdr_document_summary': ToolMetadata(
        name='get_fdr_document_summary',
        description='Get a summary of documents associated with a specific FDR.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'documents': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'explain_discrepancy': ToolMetadata(
        name='explain_discrepancy',
        description='Explain discrepancies flagged for a specific FDR.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'discrepancies': {'type': 'array'},
                'explanation': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_correction_request': ToolMetadata(
        name='get_correction_request',
        description='Get open correction requests for a specific FDR.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'correction_request': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_deadlines': ToolMetadata(
        name='get_deadlines',
        description='Get upcoming deadlines (maturity dates and correction SLAs) for the caller institution.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'total_deadlines': {'type': 'integer'},
                'deadlines': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_institution_action_summary': ToolMetadata(
        name='get_institution_action_summary',
        description='Get a summary of all actions and their statuses for the caller institution.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'summary': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_case_exceptions': ToolMetadata(
        name='get_case_exceptions',
        description='Get exception items for cases belonging to the caller institution.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'exceptions': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_fdr_risk_summary': ToolMetadata(
        name='get_fdr_risk_summary',
        description='Get risk summary for a specific FDR.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'risk_summary': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_fdr_trust_summary': ToolMetadata(
        name='get_fdr_trust_summary',
        description='Get trust badge and verification summary for a specific FDR.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'trust_summary': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_maturity_forecast': ToolMetadata(
        name='get_maturity_forecast',
        description='Get maturity forecast for FDRs belonging to the caller institution.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'days_ahead': {'type': 'integer', 'default': 90, 'description': 'Days to look ahead'},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'forecast': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_institution_dashboard_summary': ToolMetadata(
        name='get_institution_dashboard_summary',
        description='Get dashboard summary for the caller institution.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'dashboard': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_renewal_requirements': ToolMetadata(
        name='get_renewal_requirements',
        description='Get AICTE policy requirements for FDR renewal.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'policy_summary': {'type': 'string'},
                'requirements': {'type': 'array'},
                'procedure': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=False,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_release_requirements': ToolMetadata(
        name='get_release_requirements',
        description='Get AICTE policy requirements for FDR release/refund.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'policy_summary': {'type': 'string'},
                'requirements': {'type': 'array'},
                'procedure': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=False,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_policy_document': ToolMetadata(
        name='get_policy_document',
        description='Retrieve an AICTE policy document by reference.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'policy_ref': {'type': 'string', 'description': 'Policy document reference'},
            },
            'required': ['policy_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'content': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=False,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_policy_clause': ToolMetadata(
        name='get_policy_clause',
        description='Retrieve a specific clause from an AICTE policy document.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {
                'policy_ref': {'type': 'string', 'description': 'Policy document reference'},
                'clause_id': {'type': 'string', 'description': 'Clause identifier'},
            },
            'required': ['policy_ref', 'clause_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'found': {'type': 'boolean'},
                'clause': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=False,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_submission_requirements': ToolMetadata(
        name='get_submission_requirements',
        description='Get document submission requirements for FDRs.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'requirements': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=False,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_institution_profile': ToolMetadata(
        name='get_institution_profile',
        description='Get the profile of the caller institution.',
        category='a',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'profile': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),

    # --- Category B: Institutional Action Tools (state-changing) ---
    'submit_correction': ToolMetadata(
        name='submit_correction',
        description='Submit a correction request for a specific FDR.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
                'reason': {'type': 'string', 'description': 'Reason for correction'},
                'corrected_fields': {'type': 'object', 'description': 'Fields to correct'},
            },
            'required': ['fdr_ref', 'reason'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'correction_id': {'type': 'integer'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        fdr_scope=True,
        read_only=False,
        confirmation_required=True,
        risk_level='medium',
        idempotency_policy='per_user_action',
    ),
    'request_renewal': ToolMetadata(
        name='request_renewal',
        description='Request renewal for a specific FDR.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
                'new_fdr_number': {'type': 'string', 'description': 'Replacement FDR number'},
                'bank_name': {'type': 'string', 'description': 'Bank name'},
                'amount': {'type': 'number', 'description': 'Amount'},
                'issue_date': {'type': 'string', 'description': 'Issue date (ISO-8601)'},
                'maturity_date': {'type': 'string', 'description': 'Maturity date (ISO-8601)'},
                'reason': {'type': 'string', 'description': 'Reason for renewal'},
            },
            'required': ['fdr_ref', 'new_fdr_number', 'bank_name', 'amount'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'renewal_id': {'type': 'integer'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        fdr_scope=True,
        read_only=False,
        confirmation_required=True,
        risk_level='medium',
        idempotency_policy='per_user_action',
    ),
    'create_release_request': ToolMetadata(
        name='create_release_request',
        description='Create a release/refund request for a specific FDR.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
                'reason': {'type': 'string', 'description': 'Reason for release'},
                'bank_account_details': {'type': 'object', 'description': 'Bank account details'},
            },
            'required': ['fdr_ref', 'reason'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'release_request_id': {'type': 'integer'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        fdr_scope=True,
        read_only=False,
        confirmation_required=True,
        risk_level='high',
        idempotency_policy='per_user_action',
    ),
    'cancel_release_request': ToolMetadata(
        name='cancel_release_request',
        description='Cancel a pending release request.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'release_request_id': {'type': 'integer', 'description': 'Release request ID'},
            },
            'required': ['release_request_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=True,
        risk_level='medium',
    ),
    'upload_corrected_document': ToolMetadata(
        name='upload_corrected_document',
        description='Upload a corrected document for a specific FDR.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
                'document_type': {'type': 'string', 'description': 'Type of document'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'document_id': {'type': 'integer'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        fdr_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='medium',
    ),
    'resubmit_case': ToolMetadata(
        name='resubmit_case',
        description='Resubmit a case for review.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        fdr_scope=True,
        read_only=False,
        confirmation_required=True,
        risk_level='medium',
    ),
    'confirm_action': ToolMetadata(
        name='confirm_action',
        description='Confirm a pending action that requires user confirmation.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'action_id': {'type': 'string', 'description': 'Pending action ID'},
            },
            'required': ['action_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='medium',
    ),
    'get_action_status': ToolMetadata(
        name='get_action_status',
        description='Get the status of a previously submitted action.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'action_id': {'type': 'string', 'description': 'Action ID'},
            },
            'required': ['action_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'status': {'type': 'string'},
                'details': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'retry_failed_action': ToolMetadata(
        name='retry_failed_action',
        description='Retry a previously failed action.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'action_id': {'type': 'string', 'description': 'Action ID'},
            },
            'required': ['action_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=True,
        risk_level='medium',
    ),
    'download_document': ToolMetadata(
        name='download_document',
        description='Get a presigned download URL for a document.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'document_id': {'type': 'integer', 'description': 'Document ID'},
            },
            'required': ['document_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'download_url': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'download_case_report': ToolMetadata(
        name='download_case_report',
        description='Download a case report for a specific FDR.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'download_url': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'download_institution_report': ToolMetadata(
        name='download_institution_report',
        description='Download an institution-level report.',
        category='b',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'download_url': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),

    # --- Category C: Conversation and Memory Tools ---
    'get_conversation_history': ToolMetadata(
        name='get_conversation_history',
        description='Get conversation history for the current conversation.',
        category='c',
        input_schema={
            'type': 'object',
            'properties': {
                'conversation_id': {'type': 'string', 'description': 'Conversation ID'},
                'limit': {'type': 'integer', 'default': 50},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'messages': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'save_conversation_summary': ToolMetadata(
        name='save_conversation_summary',
        description='Save a summary of the current conversation.',
        category='c',
        input_schema={
            'type': 'object',
            'properties': {
                'conversation_id': {'type': 'string', 'description': 'Conversation ID'},
                'summary': {'type': 'string', 'description': 'Conversation summary'},
            },
            'required': ['conversation_id', 'summary'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='low',
    ),
    'resolve_fdr_reference': ToolMetadata(
        name='resolve_fdr_reference',
        description='Resolve an FDR reference from conversation context.',
        category='c',
        input_schema={
            'type': 'object',
            'properties': {
                'reference': {'type': 'string', 'description': 'FDR reference to resolve'},
            },
            'required': ['reference'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'resolved': {'type': 'boolean'},
                'fdr_ref': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'clarify_missing_information': ToolMetadata(
        name='clarify_missing_information',
        description='Request missing information from the user.',
        category='c',
        input_schema={
            'type': 'object',
            'properties': {
                'missing_fields': {'type': 'array', 'description': 'List of missing fields'},
                'context': {'type': 'string', 'description': 'Context for the clarification'},
            },
            'required': ['missing_fields'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'clarification_requested': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_user_preferences': ToolMetadata(
        name='get_user_preferences',
        description='Get user preferences for the Institution Assistant.',
        category='c',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'preferences': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'set_user_preferences': ToolMetadata(
        name='set_user_preferences',
        description='Set user preferences for the Institution Assistant.',
        category='c',
        input_schema={
            'type': 'object',
            'properties': {
                'preference_text': {'type': 'string', 'description': 'Preference text'},
            },
            'required': ['preference_text'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='low',
    ),
    'translate_response': ToolMetadata(
        name='translate_response',
        description='Translate a response to a target language.',
        category='c',
        input_schema={
            'type': 'object',
            'properties': {
                'text': {'type': 'string', 'description': 'Text to translate'},
                'target_language': {'type': 'string', 'description': 'Target language code'},
            },
            'required': ['text', 'target_language'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'translated_text': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),

    # --- Category D: Notification Tools ---
    'get_notifications': ToolMetadata(
        name='get_notifications',
        description='Get notifications for the caller institution.',
        category='d',
        input_schema={
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'default': 50},
            },
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'notifications': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'create_notification': ToolMetadata(
        name='create_notification',
        description='Create a notification.',
        category='d',
        input_schema={
            'type': 'object',
            'properties': {
                'title': {'type': 'string', 'description': 'Notification title'},
                'message': {'type': 'string', 'description': 'Notification message'},
                'fdr_ref': {'type': 'string', 'description': 'Related FDR reference'},
            },
            'required': ['title', 'message', 'fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'notification_id': {'type': 'integer'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='low',
    ),
    'mark_notification_read': ToolMetadata(
        name='mark_notification_read',
        description='Mark a notification as read.',
        category='d',
        input_schema={
            'type': 'object',
            'properties': {
                'notification_id': {'type': 'integer', 'description': 'Notification ID'},
            },
            'required': ['notification_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_notification_preferences': ToolMetadata(
        name='get_notification_preferences',
        description='Get notification preferences.',
        category='d',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'preferences': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'update_notification_preferences': ToolMetadata(
        name='update_notification_preferences',
        description='Update notification preferences.',
        category='d',
        input_schema={
            'type': 'object',
            'properties': {
                'recipient_mode': {'type': 'string', 'description': 'account or custom'},
                'custom_email': {'type': 'string', 'description': 'Custom email address'},
            },
            'required': ['recipient_mode'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='low',
    ),
    'send_action_reminder': ToolMetadata(
        name='send_action_reminder',
        description='Send an action reminder notification.',
        category='d',
        input_schema={
            'type': 'object',
            'properties': {
                'action_id': {'type': 'string', 'description': 'Action ID'},
                'reminder_type': {'type': 'string', 'description': 'Type of reminder'},
            },
            'required': ['action_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='low',
    ),

    # --- Category E: Validation and Security Tools ---
    'validate_tool_arguments': ToolMetadata(
        name='validate_tool_arguments',
        description='Validate arguments for a tool call.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'tool_name': {'type': 'string', 'description': 'Tool name'},
                'arguments': {'type': 'object', 'description': 'Arguments to validate'},
            },
            'required': ['tool_name', 'arguments'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'valid': {'type': 'boolean'},
                'errors': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'authorize_institution_access': ToolMetadata(
        name='authorize_institution_access',
        description='Check if the user has access to the specified institution.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'institution_id': {'type': 'integer', 'description': 'Institution ID'},
            },
            'required': ['institution_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'authorized': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'authorize_fdr_access': ToolMetadata(
        name='authorize_fdr_access',
        description='Check if the user has access to the specified FDR.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'fdr_ref': {'type': 'string', 'description': 'FDR number or reference'},
            },
            'required': ['fdr_ref'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'authorized': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        fdr_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'check_role_permission': ToolMetadata(
        name='check_role_permission',
        description='Check if the user has the required role permission.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'permission': {'type': 'string', 'description': 'Permission to check'},
            },
            'required': ['permission'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'allowed': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'check_confirmation_required': ToolMetadata(
        name='check_confirmation_required',
        description='Check if a specific action requires user confirmation.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'description': 'Action name'},
            },
            'required': ['action'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'confirmation_required': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'redact_sensitive_data': ToolMetadata(
        name='redact_sensitive_data',
        description='Redact sensitive information from text.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'text': {'type': 'string', 'description': 'Text to redact'},
            },
            'required': ['text'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'redacted_text': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'detect_prompt_injection': ToolMetadata(
        name='detect_prompt_injection',
        description='Detect potential prompt injection in user input.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'text': {'type': 'string', 'description': 'Text to analyze'},
            },
            'required': ['text'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'injection_detected': {'type': 'boolean'},
                'risk_level': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'validate_grounded_answer': ToolMetadata(
        name='validate_grounded_answer',
        description='Validate that an answer is grounded in actual evidence.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'answer': {'type': 'string', 'description': 'Answer to validate'},
                'evidence': {'type': 'array', 'description': 'Supporting evidence'},
            },
            'required': ['answer'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'grounded': {'type': 'boolean'},
                'unsupported_claims': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'check_response_policy': ToolMetadata(
        name='check_response_policy',
        description='Check if a response complies with institutional policies.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'response': {'type': 'string', 'description': 'Response to check'},
            },
            'required': ['response'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'compliant': {'type': 'boolean'},
                'violations': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'check_citation_completeness': ToolMetadata(
        name='check_citation_completeness',
        description='Check if citations are complete for RAG-based answers.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'response': {'type': 'string', 'description': 'Response to check'},
                'sources': {'type': 'array', 'description': 'Source citations'},
            },
            'required': ['response'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'complete': {'type': 'boolean'},
                'missing_citations': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'check_tool_allowlist': ToolMetadata(
        name='check_tool_allowlist',
        description='Check if a tool is in the allowlist for the Institution Assistant.',
        category='e',
        input_schema={
            'type': 'object',
            'properties': {
                'tool_name': {'type': 'string', 'description': 'Tool name'},
            },
            'required': ['tool_name'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'allowed': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),

    # --- Category F: Execution and System Management Tools ---
    'execute_institution_tool': ToolMetadata(
        name='execute_institution_tool',
        description='Execute a registered institution tool through the dispatcher.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {
                'tool_name': {'type': 'string', 'description': 'Tool name to execute'},
                'arguments': {'type': 'object', 'description': 'Tool arguments'},
            },
            'required': ['tool_name', 'arguments'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'result': {'type': 'object'},
            },
        },
        required_permissions=['institution:execute'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='medium',
    ),
    'get_tool_health': ToolMetadata(
        name='get_tool_health',
        description='Get health status of registered tools.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'health': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_provider_health': ToolMetadata(
        name='get_provider_health',
        description='Get health status of the institutional LLM provider.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'provider': {'type': 'string'},
                'healthy': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'route_llm_provider': ToolMetadata(
        name='route_llm_provider',
        description='Get the configured LLM provider routing for the Institution Assistant.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'provider': {'type': 'string'},
                'model': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'retry_read_tool': ToolMetadata(
        name='retry_read_tool',
        description='Retry a failed read-only tool.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {
                'tool_name': {'type': 'string', 'description': 'Tool name to retry'},
                'arguments': {'type': 'object', 'description': 'Tool arguments'},
            },
            'required': ['tool_name', 'arguments'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'result': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_request_trace': ToolMetadata(
        name='get_request_trace',
        description='Get trace information for the current request.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'trace_id': {'type': 'string'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_rate_limit_status': ToolMetadata(
        name='get_rate_limit_status',
        description='Get current rate limit status.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'rate_limit': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_queue_status': ToolMetadata(
        name='get_queue_status',
        description='Get current queue status for background tasks.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'queue': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_system_status': ToolMetadata(
        name='get_system_status',
        description='Get overall system status.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'status': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_cost_usage': ToolMetadata(
        name='get_cost_usage',
        description='Get cost usage for the Institution Assistant.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'cost': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_tool_metrics': ToolMetadata(
        name='get_tool_metrics',
        description='Get metrics for tool usage.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'metrics': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_safety_metrics': ToolMetadata(
        name='get_safety_metrics',
        description='Get safety metrics for the Institution Assistant.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'safety': {'type': 'object'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'get_user_feedback': ToolMetadata(
        name='get_user_feedback',
        description='Get user feedback for the Institution Assistant.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {},
            'required': [],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'feedback': {'type': 'array'},
            },
        },
        required_permissions=['institution:read'],
        institution_scope=True,
        read_only=True,
        confirmation_required=False,
        risk_level='low',
    ),
    'submit_user_feedback': ToolMetadata(
        name='submit_user_feedback',
        description='Submit user feedback about the Institution Assistant.',
        category='f',
        input_schema={
            'type': 'object',
            'properties': {
                'rating': {'type': 'string', 'description': 'helpful or not_helpful'},
                'comment': {'type': 'string', 'description': 'Optional comment'},
                'command_id': {'type': 'integer', 'description': 'Owned command execution ID'},
            },
            'required': ['rating', 'command_id'],
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
            },
        },
        required_permissions=['institution:write'],
        institution_scope=True,
        read_only=False,
        confirmation_required=False,
        risk_level='low',
    ),
}


def get_tool_metadata(name: str) -> Optional[ToolMetadata]:
    """Get metadata for a registered tool by name."""
    return TOOL_REGISTRY.get(name)


def list_enabled_tools() -> list[str]:
    """List names of all enabled tools."""
    return [name for name, meta in TOOL_REGISTRY.items() if meta.enabled]


def list_tools_by_category(category: str) -> list[str]:
    """List tool names in a given category."""
    return [
        name for name, meta in TOOL_REGISTRY.items()
        if meta.category == category and meta.enabled
    ]


def get_tool_catalog() -> list[dict[str, Any]]:
    """Get the full tool catalog for LLM consumption.

    Returns name, description, input_schema, category, read_only,
    confirmation_required, risk_level for each enabled tool.
    """
    catalog = []
    for name, meta in TOOL_REGISTRY.items():
        if not meta.enabled:
            continue
        catalog.append({
            'name': meta.name,
            'description': meta.description,
            'category': meta.category,
            'input_schema': meta.input_schema,
            'output_schema': meta.output_schema,
            'required_permissions': meta.required_permissions,
            'institution_scope': meta.institution_scope,
            'fdr_scope': meta.fdr_scope,
            'read_only': meta.read_only,
            'confirmation_required': meta.confirmation_required,
            'risk_level': meta.risk_level,
            'timeout_seconds': meta.timeout_seconds,
        })
    return catalog
