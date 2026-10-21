"""Output contract `russell_strategy_v1`.

The JSON schema is handed to the worker (Codex `--output-schema`), and the
pydantic model re-validates whatever comes back. A zero exit code alone is
never treated as success.
"""

from __future__ import annotations

import json
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

CONTRACT_ID = "russell_strategy_v1"
REVIEW_NOTICE = "DRAFT for Russell/Jame review. Not approved strategy, copy or knowledge."

Short = Annotated[str, StringConstraints(min_length=1, max_length=400, strip_whitespace=True)]
Medium = Annotated[str, StringConstraints(min_length=1, max_length=1500, strip_whitespace=True)]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Short
    purpose: Medium
    cta_intent: Short
    cta_destination_requirements: Medium


class RussellStrategy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    objective: Medium
    page_flow: Annotated[list[Short], Field(min_length=1, max_length=20)]
    sections: Annotated[list[Section], Field(min_length=1, max_length=20)]
    approved_source_references: Annotated[list[Short], Field(max_length=40)]
    assumptions: Annotated[list[Medium], Field(max_length=30)]
    missing_inputs: Annotated[list[Medium], Field(max_length=30)]
    handoff_summary: Annotated[str, StringConstraints(min_length=1, max_length=2000, strip_whitespace=True)]
    review_notice: str


def _string_list() -> dict:
    return {"type": "array", "items": {"type": "string"}}


# Strict structured-output form: every property required, no extra properties.
JSON_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "objective": {"type": "string"},
        "page_flow": _string_list(),
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "purpose": {"type": "string"},
                    "cta_intent": {"type": "string"},
                    "cta_destination_requirements": {"type": "string"},
                },
                "required": ["name", "purpose", "cta_intent", "cta_destination_requirements"],
                "additionalProperties": False,
            },
        },
        "approved_source_references": _string_list(),
        "assumptions": _string_list(),
        "missing_inputs": _string_list(),
        "handoff_summary": {"type": "string"},
        "review_notice": {"type": "string", "enum": [REVIEW_NOTICE]},
    },
    "required": [
        "objective",
        "page_flow",
        "sections",
        "approved_source_references",
        "assumptions",
        "missing_inputs",
        "handoff_summary",
        "review_notice",
    ],
    "additionalProperties": False,
}


class ContractViolation(ValueError):
    pass


def schema_for(contract: str) -> dict:
    if contract == CONTRACT_ID:
        return JSON_SCHEMA
    from .content import schema
    return schema(contract)


def schema_bytes(contract: str) -> bytes:
    return json.dumps(schema_for(contract), indent=2, sort_keys=True).encode("utf-8")


def validate_output(raw: bytes, selected_ids: list[str], max_bytes: int, contract: str = CONTRACT_ID,
                    worker_output: bool = False):
    """`worker_output`: the worker's own answer, which for Gusten has no screenshots yet (Relay adds them)."""
    if contract != CONTRACT_ID:
        from .content import validate
        try:
            return validate(raw, selected_ids, max_bytes, contract, worker_output)
        except ValueError as e:
            raise ContractViolation(str(e)) from None
    return _validate_russell(raw, selected_ids, max_bytes)


def _validate_russell(raw: bytes, selected_ids: list[str], max_bytes: int) -> RussellStrategy:
    if not raw.strip():
        raise ContractViolation("worker produced no final output")
    if len(raw) > max_bytes:
        raise ContractViolation(f"final output exceeds {max_bytes} bytes")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ContractViolation("final output is not valid JSON") from None
    try:
        out = RussellStrategy.model_validate(data)
    except ValidationError as e:
        fields = sorted({".".join(str(p) for p in err["loc"]) or "<root>" for err in e.errors()})
        raise ContractViolation(f"output does not match {CONTRACT_ID}: {', '.join(fields)[:500]}") from None
    if out.review_notice != REVIEW_NOTICE:
        raise ContractViolation("review_notice is missing or altered")
    unknown = sorted(set(out.approved_source_references) - set(selected_ids))
    if unknown:
        raise ContractViolation(f"approved_source_references cites ids that were not supplied: {', '.join(unknown)[:300]}")
    return out
