"""SDK-neutral data types between the agent loop and the Gemini SDK.

The agent loop only works with these dataclasses, so it can be tested with a fake
LLM without importing ``google.genai``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Union


@dataclass
class FunctionCall:
    name: str
    args: Dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMTurn:
    """One model turn: text and/or tool call requests.

    ``raw`` keeps the SDK's original Content (if any) so it can be sent back to the
    model on the next turn (preserving thought signatures, etc.).
    """

    text: str = ""
    function_calls: List[FunctionCall] = field(default_factory=list)
    raw: Any = None
    usage: Optional[Dict[str, int]] = None


@dataclass
class UserMsg:
    text: str


@dataclass
class ModelMsg:
    turn: LLMTurn


@dataclass
class ToolMsg:
    """Tool results, in the same order as the previous model turn's function_calls."""

    results: List[tuple[str, Dict[str, Any]]]


Message = Union[UserMsg, ModelMsg, ToolMsg]


@dataclass
class ToolSpec:
    """Describes a tool: name, description, parameter schema and the Python function to run.

    ``parameters`` is a simple JSON schema (type/properties/required/description)
    — converted to ``types.Schema`` in the Gemini layer.
    """

    name: str
    description: str
    parameters: Dict[str, Any]
    func: Callable[..., Dict[str, Any]]
