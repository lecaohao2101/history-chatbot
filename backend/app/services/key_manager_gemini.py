import os
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple, Type
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel
from app.observability import get_observability
from app.utils.config import GEMINI_TIMEOUT_SECONDS, PREFERRED_MODEL, TEXT_GENERATION_CONFIG, TEXT_GENERATION_CONFIG_STREAM, ENV_FILE, MODEL_GEN_IMAGE, THINKING_CONFIG
from app.orchestrator.llm_types import (
    FunctionCall,
    LLMTurn,
    Message,
    ModelMsg,
    ToolMsg,
    ToolSpec,
    UserMsg,
)
import base64

logger = logging.getLogger(__name__)

load_dotenv(ENV_FILE)

API_KEY = os.getenv("GOOGLE_API_KEY", "").strip()

_JSON_TYPE_MAP = {
    "string": "STRING",
    "number": "NUMBER",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
    "object": "OBJECT",
}


def _json_schema_to_schema(spec: Dict[str, Any]) -> types.Schema:
    """Convert a simple JSON schema (type/properties/items/required) into types.Schema."""
    kwargs: Dict[str, Any] = {"type": _JSON_TYPE_MAP[spec.get("type", "object")]}
    if spec.get("description"):
        kwargs["description"] = spec["description"]
    if "properties" in spec:
        kwargs["properties"] = {k: _json_schema_to_schema(v) for k, v in spec["properties"].items()}
    if spec.get("required"):
        kwargs["required"] = list(spec["required"])
    if "items" in spec:
        kwargs["items"] = _json_schema_to_schema(spec["items"])
    if "enum" in spec:
        kwargs["enum"] = list(spec["enum"])
    return types.Schema(**kwargs)


def build_tools(tools: List[ToolSpec]) -> List[types.Tool]:
    if not tools:
        return []
    declarations = [
        types.FunctionDeclaration(
            name=t.name,
            description=t.description,
            parameters=_json_schema_to_schema(t.parameters),
        )
        for t in tools
    ]
    return [types.Tool(function_declarations=declarations)]


def build_contents(messages: List[Message]) -> List[types.Content]:
    """Convert SDK-neutral Messages into Gemini types.Content."""
    contents: List[types.Content] = []
    for msg in messages:
        if isinstance(msg, UserMsg):
            contents.append(types.Content(role="user", parts=[types.Part.from_text(text=msg.text)]))
        elif isinstance(msg, ModelMsg):
            if msg.turn.raw is not None:
                contents.append(msg.turn.raw)
            else:
                parts: List[types.Part] = []
                if msg.turn.text:
                    parts.append(types.Part.from_text(text=msg.turn.text))
                for fc in msg.turn.function_calls:
                    parts.append(types.Part(function_call=types.FunctionCall(name=fc.name, args=fc.args)))
                contents.append(types.Content(role="model", parts=parts))
        elif isinstance(msg, ToolMsg):
            # The SDK's own automatic function-calling loop also uses role="user" for function_response.
            contents.append(
                types.Content(
                    role="user",
                    parts=[
                        types.Part.from_function_response(name=name, response=response)
                        for name, response in msg.results
                    ],
                )
            )
        else:  # pragma: no cover - programming error
            raise TypeError(f"Unknown message type: {type(msg)!r}")
    return contents


def extract_usage_details(response_or_chunk: Any) -> Optional[Dict[str, int]]:
    """Extract normalized token counts for LangFuse from a Gemini response or stream chunk."""
    meta = getattr(response_or_chunk, "usage_metadata", None)
    if meta is None:
        return None
    details: Dict[str, int] = {}
    prompt_tokens = getattr(meta, "prompt_token_count", None)
    output_tokens = getattr(meta, "candidates_token_count", None)
    total_tokens = getattr(meta, "total_token_count", None)
    thought_tokens = getattr(meta, "thoughts_token_count", None)
    if isinstance(prompt_tokens, int):
        details["input"] = prompt_tokens
    if isinstance(output_tokens, int):
        details["output"] = output_tokens
    if isinstance(total_tokens, int):
        details["total"] = total_tokens
    if isinstance(thought_tokens, int) and thought_tokens > 0:
        details["thoughts"] = thought_tokens
    return details or None


def consume_stream(chunks: Iterable[Any]) -> Iterator[Tuple[str, Any]]:
    """Read a Gemini stream, yielding ("text", delta) and finally ("turn", LLMTurn).

    Keeps all original parts so they can be sent back to the model on the next turn.
    """
    all_parts: List[Any] = []
    texts: List[str] = []
    calls: List[FunctionCall] = []
    usage: Optional[Dict[str, int]] = None
    for chunk in chunks:
        chunk_usage = extract_usage_details(chunk)
        if chunk_usage:
            usage = chunk_usage
        candidates = getattr(chunk, "candidates", None) or []
        if not candidates:
            continue
        content = getattr(candidates[0], "content", None)
        for part in (getattr(content, "parts", None) or []):
            all_parts.append(part)
            fc = getattr(part, "function_call", None)
            if fc is not None and getattr(fc, "name", None):
                calls.append(FunctionCall(name=fc.name, args=dict(fc.args or {})))
                continue
            text = getattr(part, "text", None)
            if text and not getattr(part, "thought", False):
                texts.append(text)
                yield "text", text
    raw = types.Content(role="model", parts=all_parts) if all_parts else None
    yield "turn", LLMTurn(text="".join(texts), function_calls=calls, raw=raw, usage=usage)


class GeminiKeyManager:
    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
        generation_config: Optional[dict[str, Any]] = None,
        stream_config: Optional[dict[str, Any]] = None,
        client: Optional[genai.Client] = None,
    ):
        self.api_key: str = api_key or API_KEY
        self.model_name: str = model_name or PREFERRED_MODEL
        self.generation_config: types.GenerateContentConfig = generation_config or TEXT_GENERATION_CONFIG
        self.stream_config: types.GenerateContentConfig = stream_config or TEXT_GENERATION_CONFIG_STREAM
        self.client = client or genai.Client(
            api_key=self.api_key,
            http_options=types.HttpOptions(
                timeout=int(GEMINI_TIMEOUT_SECONDS * 1000),  # milliseconds; becomes the httpx timeout (read timeout is per chunk when streaming)
                retry_options=types.HttpRetryOptions(attempts=3),
            ),
        )

    def generate_content(self, contents: Any, **kwargs: Any):
        obs = get_observability()
        with obs.observation(
            "gemini.generate_content",
            as_type="generation",
            model=self.model_name,
            input=str(contents)[:1500],
        ) as gen:
            resp = self.client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=self.generation_config,
                **kwargs,
            )
            gen.update(
                output=(getattr(resp, "text", None) or "")[:1500],
                usage_details=extract_usage_details(resp),
            )
            return resp

    def stream_content(self, contents: Any, use_stream_config: bool = True, **kwargs: Any) -> Iterator[str]:
        obs = get_observability()
        with obs.observation(
            "gemini.stream_content",
            as_type="generation",
            model=self.model_name,
            input=str(contents)[:1500],
        ) as gen:
            chunks_text: List[str] = []
            usage: Optional[Dict[str, int]] = None
            first_token_at: Optional[datetime] = None
            for chunk in self.client.models.generate_content_stream(
                model=self.model_name,
                contents=contents,
                config=self.stream_config,
                **kwargs,
            ):
                chunk_usage = extract_usage_details(chunk)
                if chunk_usage:
                    usage = chunk_usage
                text = getattr(chunk, "text", None)
                if text:
                    if first_token_at is None:
                        first_token_at = datetime.now(timezone.utc)
                    chunks_text.append(text)
                    yield text
                    continue
                try:
                    parts = chunk.candidates[0].content.parts or []
                    merged = "".join(p.text for p in parts if getattr(p, "text", None))
                    if merged:
                        if first_token_at is None:
                            first_token_at = datetime.now(timezone.utc)
                        chunks_text.append(merged)
                        yield merged
                except Exception:
                    continue
            gen.update(
                output="".join(chunks_text)[:2000],
                completion_start_time=first_token_at,
                usage_details=usage,
            )

    def generate_structured(
        self,
        prompt: str,
        schema: Type[BaseModel],
        *,
        system_instruction: Optional[str] = None,
        temperature: float = 0.3,
        model: Optional[str] = None,
    ) -> BaseModel:
        """Call the model in schema-constrained JSON mode (no tools) and return a Pydantic object.

        The schema must not have defaults/Optional (the Gemini API does not support them reliably).
        """
        target_model = model or self.model_name
        obs = get_observability()
        with obs.observation(
            f"gemini.structured.{schema.__name__}",
            as_type="generation",
            model=target_model,
            model_parameters={"temperature": temperature, "schema": schema.__name__},
            input=prompt[:2000],
        ) as gen:
            response = self.client.models.generate_content(
                model=target_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=temperature,
                    thinking_config=THINKING_CONFIG,
                    response_mime_type="application/json",
                    response_schema=schema,
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                ),
            )
            usage = extract_usage_details(response)
            parsed = getattr(response, "parsed", None)
            if isinstance(parsed, schema):
                gen.update(output=parsed.model_dump(), usage_details=usage)
                return parsed
            text = (getattr(response, "text", None) or "").strip()
            if not text:
                gen.update(level="ERROR", status_message="Empty structured response", usage_details=usage)
                raise ValueError("Model returned an empty structured response")
            validated = schema.model_validate(json.loads(text))
            gen.update(output=validated.model_dump(), usage_details=usage)
            return validated

    def stream_with_tools(
        self,
        messages: List[Message],
        tools: List[ToolSpec],
        system_instruction: Optional[str] = None,
        temperature: float = 0.5,
        model: Optional[str] = None,
    ) -> Iterator[Tuple[str, Any]]:
        """One model turn that may call tools, streaming each text chunk.

        Yields ("text", str) per chunk and ("turn", LLMTurn) at the end. Tools are
        called manually (automatic function calling is disabled) and are NEVER
        combined with a JSON response_mime_type.
        """
        target_model = model or self.model_name
        obs = get_observability()
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
            thinking_config=THINKING_CONFIG,
            tools=build_tools(tools) or None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        with obs.observation(
            "gemini.stream_with_tools",
            as_type="generation",
            model=target_model,
            model_parameters={"temperature": temperature, "tools": [t.name for t in tools]},
            input=[type(m).__name__ for m in messages],
        ) as gen:
            stream = self.client.models.generate_content_stream(
                model=target_model,
                contents=build_contents(messages),
                config=config,
            )
            first_token_at: Optional[datetime] = None
            final_turn: Optional[LLMTurn] = None
            for kind, value in consume_stream(stream):
                if kind == "text" and first_token_at is None:
                    first_token_at = datetime.now(timezone.utc)
                elif kind == "turn":
                    final_turn = value
                yield kind, value
            if final_turn is not None:
                gen.update(
                    output={
                        "text": final_turn.text[:2000],
                        "function_calls": [{"name": fc.name, "args": fc.args} for fc in final_turn.function_calls],
                    },
                    completion_start_time=first_token_at,
                    usage_details=final_turn.usage,
                )

    def generate_image(self, prompt: str) -> tuple[str, str] | None:
        obs = get_observability()
        try:
            with obs.observation(
                "gemini.generate_image",
                as_type="generation",
                model=MODEL_GEN_IMAGE,
                input=prompt[:1000],
            ) as gen:
                response = self.client.models.generate_content(
                    model=MODEL_GEN_IMAGE,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_modalities=["IMAGE"],
                    ),
                )
                usage = extract_usage_details(response)
                if response.parts:
                    for part in response.parts:
                        if part.inline_data:
                            mime_type = part.inline_data.mime_type or "application/octet-stream"
                            logger.info(f"✅ Image generated successfully (Mime: {mime_type})")
                            image_bytes = part.inline_data.data
                            gen.update(output={"mime_type": mime_type, "bytes": len(image_bytes)}, usage_details=usage)
                            return (mime_type, base64.b64encode(image_bytes).decode("utf-8"))

                logger.warning("⚠️ No image part found in response")
                gen.update(level="WARNING", status_message="No image part found", usage_details=usage)
                return None

        except Exception as e:
            logger.error(f"❌ Image generation failed: {e}")
            return None

if API_KEY:
    key_manager = GeminiKeyManager()
else:
    key_manager = None
    logging.warning("No API key found! Please set GOOGLE_API_KEY in environment variables.")
