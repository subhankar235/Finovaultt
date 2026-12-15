"""Versioned, deterministic workflow graph. LLMs do not choose transitions."""
from dataclasses import dataclass

WORKFLOW_VERSION = 'fdr-case-v2'
LEGACY_WORKFLOW_VERSION = 'fdr-case-v1'
LEGACY_START_NODE = 'extract_document'


@dataclass(frozen=True)
class NodeDefinition:
    key: str
    side_effect_class: str
    max_attempts: int = 3
    retry_base_seconds: int = 2
    timeout_seconds: int = 120


NODES = {
    'get_fdr_context': NodeDefinition('get_fdr_context', 'pure'),
    'retrieve_document': NodeDefinition('retrieve_document', 'pure', timeout_seconds=180),
    'extract_document': NodeDefinition('extract_document', 'pure', timeout_seconds=180),
    'validate_fields': NodeDefinition('validate_fields', 'pure'),
    'detect_discrepancies': NodeDefinition('detect_discrepancies', 'pure'),
    'verify_bank': NodeDefinition('verify_bank', 'idempotent_effect', timeout_seconds=30),
    'evaluate_policy': NodeDefinition('evaluate_policy', 'pure'),
    'persist_result': NodeDefinition('persist_result', 'idempotent_effect'),
    'route_case': NodeDefinition('route_case', 'idempotent_effect'),
}
START_NODE = 'get_fdr_context'

NODE_LABELS = {
    'get_fdr_context':'Load FDR and verification context',
    'retrieve_document':'Retrieve and integrity-check document',
    'extract_document':'Extract document fields',
    'validate_fields':'Validate declarations and extracted fields',
    'detect_discrepancies':'Detect declaration and evidence discrepancies',
    'verify_bank':'Query configured demo-bank gateway',
    'evaluate_policy':'Evaluate deterministic verification policy',
    'persist_result':'Persist verification evidence and history',
    'route_case':'Route case for correction or official review',
}
WORKFLOW_EDGES = [
    {'id':'context-to-retrieve','source':'get_fdr_context','target':'retrieve_document'},
    {'id':'retrieve-to-extract','source':'retrieve_document','target':'extract_document'},
    {'id':'extract-to-validate','source':'extract_document','target':'validate_fields'},
    {'id':'validate-to-discrepancies','source':'validate_fields','target':'detect_discrepancies'},
    {'id':'discrepancies-to-bank','source':'detect_discrepancies','target':'verify_bank'},
    {'id':'bank-to-policy','source':'verify_bank','target':'evaluate_policy'},
    {'id':'policy-to-persist','source':'evaluate_policy','target':'persist_result'},
    {'id':'persist-to-route','source':'persist_result','target':'route_case'},
    {'id':'route-to-correction','source':'route_case','target':'outcome-correction','label':'correction'},
    {'id':'route-to-review','source':'route_case','target':'outcome-review','label':'human review'},
]
WORKFLOW_OUTCOMES = [
    {'id':'outcome-correction','label':'Correction required','state':'correction_required',
     'kind':'business_outcome'},
    {'id':'outcome-review','label':'AICTE Official review','state':'ready_for_review',
     'kind':'business_outcome'},
]


def public_definition(workflow_version: str | None = None) -> dict:
    """Expose the immutable executor graph and clearly labeled non-executable outcomes."""
    legacy = workflow_version == LEGACY_WORKFLOW_VERSION
    graph_nodes = (
        [
            NodeDefinition('extract_document', 'pure', timeout_seconds=180),
            NodeDefinition('validate_fields', 'idempotent_effect'),
            NodeDefinition('route_case', 'idempotent_effect'),
        ] if legacy else list(NODES.values())
    )
    labels = NODE_LABELS
    edges = WORKFLOW_EDGES
    if legacy:
        labels = {
            'extract_document': 'Extract document fields',
            'validate_fields': 'Validate and verify FDR evidence',
            'route_case': 'Route case for correction or official review',
        }
        edges = [
            {'id':'extract-to-validate','source':'extract_document','target':'validate_fields'},
            {'id':'validate-to-route','source':'validate_fields','target':'route_case'},
            *WORKFLOW_EDGES[-2:],
        ]
    return {
        'version':LEGACY_WORKFLOW_VERSION if legacy else WORKFLOW_VERSION,
        'editable':False,
        'nodes':[{'key':node.key,'label':labels[node.key],
            'side_effect_class':node.side_effect_class,'max_attempts':node.max_attempts,
            'timeout_seconds':node.timeout_seconds,
            'start':node.key==(LEGACY_START_NODE if legacy else START_NODE)}
            for node in graph_nodes],
        'outcomes':WORKFLOW_OUTCOMES,
        'edges':edges,
    }

def next_node(node_key: str, branch: str | None = None,
              workflow_version: str | None = None) -> str | None:
    if workflow_version == LEGACY_WORKFLOW_VERSION:
        if node_key == 'extract_document': return 'validate_fields'
        if node_key == 'validate_fields': return 'route_case'
        if node_key == 'route_case': return None
        raise ValueError(f'Unknown legacy workflow node: {node_key}')
    if branch == 'correction': return None
    order = list(NODES)
    if node_key in order and node_key != order[-1]:
        return order[order.index(node_key) + 1]
    if node_key == 'route_case': return None
    raise ValueError(f'Unknown workflow node: {node_key}')


def downstream_nodes(node_key: str, workflow_version: str | None = None) -> list[str]:
    if workflow_version == LEGACY_WORKFLOW_VERSION:
        order = [LEGACY_START_NODE, 'validate_fields', 'route_case']
        if node_key not in order: raise ValueError(f'Unknown legacy workflow node: {node_key}')
        return order[order.index(node_key):]
    order=list(NODES)
    if node_key not in order: raise ValueError(f'Unknown workflow node: {node_key}')
    return order[order.index(node_key):]
