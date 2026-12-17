"""Centralized AI response formatting service.

Converts raw LLM output and tool execution results into polished, structured
responses suitable for presentation in the Finovault Command Center.

Design principles:
- Deterministic formatting only - no additional LLM calls for formatting
- Structured response contract with response_type, title, summary, sections
- Works with both streaming and non-streaming responses
- Preserves factual accuracy - never invents results
- Graceful degradation for malformed inputs
"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timezone
from typing import Any


logger = logging.getLogger(__name__)


def _escape_html(text: str) -> str:
    """Escape HTML to prevent XSS."""
    return html.escape(str(text or ""), quote=True)


def _clean_markdown_artifacts(text: str) -> str:
    """Remove common raw markdown artifacts that should not appear in UI."""
    if not text:
        return ""
    # Remove stray markdown heading markers at line starts
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # Remove stray bold/italic markers that are unmatched
    text = re.sub(r"\*\*(?!\*|\s)", "", text)
    text = re.sub(r"\*(?!\*)", "", text)
    # Remove stray backticks not in pairs
    backticks = text.count("`")
    if backticks % 2 == 1:
        text = text.replace("`", "")
    return text.strip()


def _slugify(text: str) -> str:
    """Create a URL-safe anchor from heading text."""
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


class FormatResult:
    """Structured result of formatting an email response."""

    def __init__(
        self,
        *,
        response_type: str = "text",
        title: str | None = None,
        summary: str | None = None,
        sections: list[dict] | None = None,
        tables: list[dict] | None = None,
        code_blocks: list[dict] | None = None,
        status: str | None = None,
        warnings: list[str] | None = None,
        execution_metadata: dict | None = None,
        raw_text: str | None = None,
    ):
        self.response_type = response_type
        self.title = title
        self.summary = summary
        self.sections = sections or []
        self.tables = tables or []
        self.code_blocks = code_blocks or []
        self.status = status
        self.warnings = warnings or []
        self.execution_metadata = execution_metadata or {}
        self.raw_text = raw_text

    def to_dict(self) -> dict:
        return {
            "response_type": self.response_type,
            "title": self.title,
            "summary": self.summary,
            "sections": self.sections,
            "tables": self.tables,
            "code_blocks": self.code_blocks,
            "status": self.status,
            "warnings": self.warnings,
            "execution_metadata": self.execution_metadata,
            "raw_text": self.raw_text,
        }


def format_command_result(
    tool_name: str,
    tool_result: dict,
    actor_role: str | None = None,
) -> FormatResult:
    """Format a tool execution result into a structured response.

    Reuses existing grounded_fallback logic but adds structure.
    """
    from app.services.llm_service import grounded_fallback

    fallback_text = grounded_fallback(tool_name, tool_result)

    # Build structured sections from common tool result patterns
    sections: list[dict] = []
    tables: list[dict] = []
    warnings: list[str] = []
    status = "succeeded"

    records = (
        tool_result.get("results")
        or tool_result.get("records")
        or tool_result.get("targets")
        or []
    )
    groups = tool_result.get("grouped_by_institution")

    # Build tables from structured data
    if groups and isinstance(groups, dict):
        for institution_name, institution_records in groups.items():
            if isinstance(institution_records, list) and institution_records:
                tables.append(
                    {
                        "title": institution_name,
                        "columns": [
                            "FDR Number",
                            "Bank",
                            "Amount",
                            "Maturity",
                            "Status",
                        ],
                        "rows": [
                            [
                                r.get("fdr_number", "—"),
                                r.get("bank_name", "—"),
                                r.get("amount", "—"),
                                r.get("maturity_date", "—"),
                                r.get("lifecycle_state", r.get("record_status", "—")),
                            ]
                            for r in institution_records[:20]
                        ],
                        "truncated": len(institution_records) > 20,
                    }
                )
    elif isinstance(records, list) and records:
        # Determine columns from first record
        first = records[0] if records else {}
        if isinstance(first, dict):
            keys = list(first.keys())[:6]
            tables.append(
                {
                    "title": "Results",
                    "columns": [k.replace("_", " ").title() for k in keys],
                    "rows": [
                        [str(r.get(k, "—")) for k in keys]
                        for r in records[:50]
                    ],
                    "truncated": len(records) > 50,
                }
            )

    # Build summary section
    summary_lines: list[str] = []
    total = tool_result.get("total_count") or tool_result.get("found") or len(records)
    returned = tool_result.get("returned_count") or len(records)
    if total:
        summary_lines.append(
            f"Found {total} record(s), showing {returned}"
            + (f" (capped)" if tool_result.get("truncated") else "")
            + "."
        )
    else:
        summary_lines.append("No matching records were found.")

    if warnings:
        warnings.extend(warnings)

    return FormatResult(
        response_type="command_result",
        title=f"{tool_name.replace('_', ' ').title()} Results",
        summary="\n".join(summary_lines),
        sections=sections,
        tables=tables,
        status=status,
        warnings=warnings,
        execution_metadata={
            "tool": tool_name,
            "record_count": len(records) if isinstance(records, list) else 0,
            "total_count": total,
            "truncated": tool_result.get("truncated", False),
        },
        raw_text=fallback_text,
    )


def format_workflow_result(
    workflow_state: dict,
    verification_result: dict | None = None,
) -> FormatResult:
    """Format a workflow execution result."""
    sections: list[dict] = []
    warnings: list[str] = []
    status = workflow_state.get("status", "unknown")

    # Build sections from workflow state
    if workflow_state.get("workflow_id"):
        sections.append(
            {
                "title": "Workflow Instance",
                "items": [
                    ("Workflow ID", str(workflow_state.get("workflow_id"))),
                    (
                        "Lifecycle State",
                        workflow_state.get("lifecycle_state", "not recorded"),
                    ),
                    (
                        "Execution State",
                        workflow_state.get("execution_state", "not recorded"),
                    ),
                    ("Current Node", workflow_state.get("current_node", "—")),
                ],
            }
        )

    if verification_result:
        bank_result = verification_result.get("bank_result") or {}
        discrepancies = verification_result.get("discrepancies") or []
        sections.append(
            {
                "title": "Verification Results",
                "items": [
                    (
                        "Bank Status",
                        bank_result.get(
                            "verification_status",
                            bank_result.get("status", "not recorded"),
                        ),
                    ),
                    ("Discrepancies", str(len(discrepancies))),
                    (
                        "Bank Reference",
                        bank_result.get("reference", "not recorded"),
                    ),
                ],
            }
        )
        if discrepancies:
            warnings.append(
                f"{len(discrepancies)} discrepancy record(s) found requiring review"
            )

    return FormatResult(
        response_type="workflow_result",
        title="Workflow Execution Result",
        summary=workflow_state.get("result_summary", "Workflow execution completed."),
        sections=sections,
        status=status,
        warnings=warnings,
        raw_text=str(workflow_state.get("result_summary", "")),
    )


def format_text_response(text: str) -> FormatResult:
    """Format plain text response into structured sections.

    Splits on double newlines into paragraphs, detects headings.
    """
    if not text:
        return FormatResult(response_type="text", raw_text="")

    # Clean markdown artifacts
    cleaned = _clean_markdown_artifacts(text)

    # Split into paragraphs
    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]

    sections: list[dict] = []
    for para in paragraphs:
        # Detect headings (short lines without ending punctuation)
        if len(para) < 80 and not para.endswith((".", "!", "?", ":")):
            sections.append(
                {
                    "type": "heading",
                    "content": para,
                    "anchor": _slugify(para),
                }
            )
        else:
            sections.append({"type": "paragraph", "content": para})

    return FormatResult(
        response_type="text",
        title=None,
        summary=None,
        sections=sections,
        raw_text=text,
    )


def format_completion_notification(
    schedule_name: str,
    command_text: str,
    execution_result: dict,
    scheduled_for: str | None = None,
    completed_at: str | None = None,
) -> FormatResult:
    """Format a scheduled command completion notification."""
    status = execution_result.get("status", "unknown")
    result_summary = execution_result.get("result_summary", "No summary available.")
    result_data = execution_result.get("result") or {}

    sections: list[dict] = [
        {
            "title": "Task Details",
            "items": [
                ("Schedule", schedule_name),
                ("Command", command_text[:200]),
                ("Scheduled For", scheduled_for or "Not specified"),
                ("Completed At", completed_at or "Not recorded"),
                ("Status", status.title().replace("_", " ")),
            ],
        }
    ]

    # Add result details if available
    if result_data and isinstance(result_data, dict):
        items = []
        for key, value in list(result_data.items())[:6]:
            if value is not None and value != "":
                items.append((key.replace("_", " ").title(), str(value)[:100]))
        if items:
            sections.append({"title": "Execution Details", "items": items})

    warnings: list[str] = []
    if status != "succeeded":
        warnings.append(f"Task completed with status: {status}")
        if execution_result.get("error"):
            warnings.append(f"Error: {execution_result['error']}")

    return FormatResult(
        response_type="completion_notification",
        title=f"Scheduled Task Complete: {schedule_name}",
        summary=result_summary,
        sections=sections,
        status=status,
        warnings=warnings,
        raw_text=result_summary,
    )