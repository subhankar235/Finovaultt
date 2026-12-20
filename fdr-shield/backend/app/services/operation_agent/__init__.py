"""Operation Agent LangGraph agent package.

Multi-agent architecture for operational recovery:

1. Safety and Validation Agent - prompt injection detection, PII redaction
2. Supervisor / Orchestrator Agent - routing and coordination
3. Incident Investigation Agent - diagnostic evidence gathering
4. Recovery Planning Agent - structured recovery plan creation
5. Tool Discovery and Selection Agent - dynamic tool discovery from registry
6. Tool Execution Agent - secure tool execution via dispatcher
7. Verification Agent - independent recovery verification
8. Memory and Context Agent - conversation history and previous outcomes
"""

from app.services.operation_agent.state import OperationAgentState
from app.services.operation_agent.graph import (
    build_operation_agent_graph,
    run_operation_agent_graph,
)
from app.services.operation_agent.safety_validation import safety_validation_agent
from app.services.operation_agent.supervisor import supervisor_agent
from app.services.operation_agent.investigation import investigation_agent
from app.services.operation_agent.planning import planning_agent
from app.services.operation_agent.tool_discovery import tool_discovery_agent
from app.services.operation_agent.tool_execution import tool_execution_agent
from app.services.operation_agent.verification import verification_agent
from app.services.operation_agent.memory import memory_agent

__all__ = [
    'OperationAgentState',
    'build_operation_agent_graph',
    'run_operation_agent_graph',
    'safety_validation_agent',
    'supervisor_agent',
    'investigation_agent',
    'planning_agent',
    'tool_discovery_agent',
    'tool_execution_agent',
    'verification_agent',
    'memory_agent',
]
