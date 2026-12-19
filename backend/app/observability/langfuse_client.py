"""LangFuse 5.x OpenTelemetry observability wrapper with safe no-op fallback.

When ``LANGFUSE_ENABLED=0`` or ``LANGFUSE_PUBLIC_KEY`` / ``LANGFUSE_SECRET_KEY`` are unset,
the service acts as a zero-overhead no-op so local runs and unit tests never fail or
attempt network exports.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Dict, Iterator, List, Literal, Optional

from langfuse import Langfuse, propagate_attributes
from langfuse.types import TraceContext

from app.utils.config import (
    LANGFUSE_BASE_URL,
    LANGFUSE_ENABLED,
    LANGFUSE_ENVIRONMENT,
    LANGFUSE_PUBLIC_KEY,
    LANGFUSE_RELEASE,
    LANGFUSE_SAMPLE_RATE,
    LANGFUSE_SECRET_KEY,
)

logger = logging.getLogger(__name__)

ObservationType = Literal[
    "span",
    "agent",
    "generation",
    "tool",
    "retriever",
    "evaluator",
    "chain",
    "embedding",
    "guardrail",
]

_active_trace_context: ContextVar[Optional[TraceContext]] = ContextVar("langfuse_active_trace_context", default=None)


class _NoopSpan:
    trace_id: Optional[str] = None
    id: Optional[str] = None

    def update(self, **_: Any) -> "_NoopSpan":
        return self

    def end(self, **_: Any) -> None:
        return None


class TraceHandle:
    """Explicit root-trace handle safe to hold across async generator ``yield`` boundaries."""

    def __init__(self, span: Any, trace_id: Optional[str], parent_span_id: Optional[str]) -> None:
        self._span = span
        self.trace_id = trace_id
        self.parent_span_id = parent_span_id

    @property
    def trace_context(self) -> Optional[TraceContext]:
        if not self.trace_id:
            return None
        if self.parent_span_id:
            return TraceContext(trace_id=self.trace_id, parent_span_id=self.parent_span_id)
        return TraceContext(trace_id=self.trace_id)

    def update(self, **kwargs: Any) -> None:
        try:
            self._span.update(**kwargs)
        except Exception as e:  # noqa: BLE001 - observability must never break responses
            logger.debug("TraceHandle.update ignored error: %s", e)

    def end(self) -> None:
        try:
            self._span.end()
        except Exception as e:  # noqa: BLE001
            logger.debug("TraceHandle.end ignored error: %s", e)


def _create_default_client() -> Optional[Langfuse]:
    if not LANGFUSE_ENABLED:
        return None
    if not (LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY):
        return None
    kwargs: Dict[str, Any] = {
        "public_key": LANGFUSE_PUBLIC_KEY,
        "secret_key": LANGFUSE_SECRET_KEY,
        "base_url": LANGFUSE_BASE_URL,
        "environment": LANGFUSE_ENVIRONMENT,
        "sample_rate": LANGFUSE_SAMPLE_RATE,
    }
    if LANGFUSE_RELEASE:
        kwargs["release"] = LANGFUSE_RELEASE
    try:
        return Langfuse(**kwargs)
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to initialize LangFuse client; tracing disabled: %s", e)
        return None


class ObservabilityService:
    """Thin facade over LangFuse 5.x OTEL client with null-safe helpers."""

    def __init__(self, client: Optional[Langfuse] = None, *, enabled: Optional[bool] = None) -> None:
        self._client: Optional[Langfuse] = client
        self._enabled = (client is not None) if enabled is None else enabled

    @classmethod
    def from_env(cls) -> "ObservabilityService":
        client = _create_default_client()
        return cls(client=client, enabled=client is not None)

    @property
    def enabled(self) -> bool:
        return bool(self._enabled and self._client is not None)

    @property
    def client(self) -> Optional[Langfuse]:
        return self._client

    def current_trace_context(self) -> Optional[TraceContext]:
        return _active_trace_context.get()

    def new_trace_id(self) -> Optional[str]:
        """A fresh trace id, so work done before the root span exists (routing) can join the same trace."""
        if not self.enabled or self._client is None:
            return None
        try:
            return self._client.create_trace_id()
        except Exception as e:  # noqa: BLE001
            logger.debug("new_trace_id failed: %s", e)
            return None

    def start_root_trace(
        self,
        name: str,
        *,
        trace_id: Optional[str] = None,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        input: Any = None,
        metadata: Optional[Dict[str, Any]] = None,
        tags: Optional[List[str]] = None,
        trace_name: Optional[str] = None,
    ) -> TraceHandle:
        if not self.enabled or self._client is None:
            return TraceHandle(_NoopSpan(), None, None)
        try:
            with propagate_attributes(
                user_id=user_id,
                session_id=session_id,
                metadata=metadata,
                tags=tags,
                trace_name=trace_name or name,
            ):
                root = self._client.start_observation(
                    trace_context=TraceContext(trace_id=trace_id) if trace_id else None,
                    name=name,
                    as_type="span",
                    input=input,
                    metadata=metadata,
                )
            return TraceHandle(root, getattr(root, "trace_id", None), getattr(root, "id", None))
        except Exception as e:  # noqa: BLE001
            logger.debug("start_root_trace failed: %s", e)
            return TraceHandle(_NoopSpan(), None, None)

    @contextmanager
    def bind_trace_id(self, trace_id: Optional[str]) -> Iterator[None]:
        """Make observations opened inside the block (and LLM calls they make) belong to ``trace_id``."""
        with self.bind_trace_context(TraceContext(trace_id=trace_id) if trace_id else None):
            yield

    @contextmanager
    def bind_trace_context(self, trace_context: Optional[TraceContext]) -> Iterator[None]:
        token = _active_trace_context.set(trace_context)
        try:
            yield
        finally:
            _active_trace_context.reset(token)

    @contextmanager
    def observation(
        self,
        name: str,
        *,
        as_type: ObservationType = "span",
        trace_context: Optional[TraceContext] = None,
        input: Any = None,
        output: Any = None,
        metadata: Optional[Dict[str, Any]] = None,
        model: Optional[str] = None,
        model_parameters: Optional[Dict[str, Any]] = None,
        usage_details: Optional[Dict[str, int]] = None,
        completion_start_time: Optional[datetime] = None,
        level: Optional[Literal["DEBUG", "DEFAULT", "WARNING", "ERROR"]] = None,
        status_message: Optional[str] = None,
    ) -> Iterator[Any]:
        """Open a nested observation inside a normal (non-yielding) function or async def."""
        if not self.enabled or self._client is None:
            yield _NoopSpan()
            return

        effective_ctx = trace_context if trace_context is not None else _active_trace_context.get()
        obs_kwargs: Dict[str, Any] = {
            "name": name,
            "as_type": as_type,
        }
        if effective_ctx is not None:
            obs_kwargs["trace_context"] = effective_ctx
        if input is not None:
            obs_kwargs["input"] = input
        if output is not None:
            obs_kwargs["output"] = output
        if metadata is not None:
            obs_kwargs["metadata"] = metadata
        if model is not None:
            obs_kwargs["model"] = model
        if model_parameters is not None:
            obs_kwargs["model_parameters"] = model_parameters
        if usage_details is not None:
            obs_kwargs["usage_details"] = usage_details
        if completion_start_time is not None:
            obs_kwargs["completion_start_time"] = completion_start_time
        if level is not None:
            obs_kwargs["level"] = level
        if status_message is not None:
            obs_kwargs["status_message"] = status_message

        with self._client.start_as_current_observation(**obs_kwargs) as span:
            child_ctx = (
                TraceContext(trace_id=span.trace_id, parent_span_id=span.id)
                if getattr(span, "trace_id", None) and getattr(span, "id", None)
                else effective_ctx
            )
            token = _active_trace_context.set(child_ctx)
            try:
                yield span
            finally:
                _active_trace_context.reset(token)

    def record_score(
        self,
        *,
        trace_id: Optional[str],
        name: str,
        value: float | str,
        data_type: Literal["NUMERIC", "CATEGORICAL", "BOOLEAN", "TEXT", "CORRECTION"] = "NUMERIC",
        comment: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        observation_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        """Create a score linked to its trace; session_id is accepted for caller compatibility."""
        if not self.enabled or self._client is None or not trace_id:
            return
        try:
            self._client.create_score(
                trace_id=trace_id,
                name=name,
                value=value,
                data_type=data_type,
                comment=comment,
                metadata=metadata,
                observation_id=observation_id,
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("record_score(%s) ignored error: %s", name, e)

    def flush(self) -> None:
        if self.enabled and self._client is not None:
            try:
                self._client.flush()
            except Exception as e:  # noqa: BLE001
                logger.debug("LangFuse flush ignored error: %s", e)

    def shutdown(self) -> None:
        if self.enabled and self._client is not None:
            try:
                self._client.shutdown()
            except Exception as e:  # noqa: BLE001
                logger.debug("LangFuse shutdown ignored error: %s", e)


observability = ObservabilityService.from_env()


def get_observability() -> ObservabilityService:
    return observability


def set_observability(service: ObservabilityService) -> None:
    global observability
    observability = service
