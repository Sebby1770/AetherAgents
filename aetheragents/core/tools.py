"""Tools: callables an agent can invoke, with JSON-Schema generated from the
function signature.

The previous implementation registered every tool with an *empty* parameter
schema, so models could never learn what arguments to pass. This version
introspects the signature and type hints to build a proper schema, and adds a
:func:`tool` decorator for ergonomic definitions.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import typing
from collections.abc import Callable
from dataclasses import dataclass, field
from types import GenericAlias
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

from .errors import ToolError, ToolNotFoundError


class ToolResult(BaseModel):
    """The outcome of executing a tool."""

    content: str
    summary: str
    ok: bool = True
    error: str | None = None


@dataclass
class Tool:
    """A registered tool: a callable plus the schema advertised to the model."""

    name: str
    description: str
    func: Callable[..., Any]
    parameters: dict[str, Any]
    is_async: bool
    _argument_model: type[BaseModel] | None = field(default=None, repr=False)

    def validate_arguments(self, args: dict[str, Any]) -> dict[str, Any]:
        """Validate JSON arguments and return typed values for the callable.

        Validation happens before any user code runs. Defaults, nested models,
        enums and constrained annotations use the same model as the schema.
        Manually constructed Tools retain their existing invocation behavior.
        """
        if not isinstance(args, dict):
            raise ToolError("Tool arguments must be an object")
        if self._argument_model is None:
            return args
        try:
            validated = self._argument_model.model_validate_json(
                json.dumps(args, allow_nan=False), strict=True
            )
        except (ValueError, TypeError) as exc:
            raise ToolError(f"Invalid arguments for {self.name}: {exc}") from exc
        # model_dump would turn nested models back into dictionaries, losing
        # the Python types the callable explicitly requested.
        return {
            **{
                info.alias or name: getattr(validated, name)
                for name, info in type(validated).model_fields.items()
            },
            **(validated.model_extra or {}),
        }

    def to_schema(self) -> dict[str, Any]:
        """Render in OpenAI / LiteLLM ``tools`` format."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def _build_argument_model(func: Callable[..., Any]) -> type[BaseModel]:
    """Compile a callable's accepted keyword arguments into a Pydantic model."""
    try:
        sig = inspect.signature(func)
        hint_source = func if inspect.isroutine(func) else type(func).__call__
        hints = typing.get_type_hints(hint_source, include_extras=True)
    except (TypeError, NameError) as exc:
        raise TypeError(f"Cannot resolve tool signature for {func!r}: {exc}") from exc

    fields: dict[str, Any] = {}
    extra: Literal["forbid", "allow"] = "forbid"
    extra_annotation: Any = Any
    for pname, param in sig.parameters.items():
        if param.kind in (param.POSITIONAL_ONLY, param.VAR_POSITIONAL):
            raise TypeError(
                f"Tool parameter {pname!r} must accept keyword arguments; "
                "positional-only parameters and *args are not supported"
            )
        annotation = hints.get(pname, param.annotation)
        if annotation is inspect.Parameter.empty:
            annotation = Any
        if param.kind is param.VAR_KEYWORD:
            extra = "allow"
            extra_annotation = annotation
            continue
        default = ... if param.default is inspect.Parameter.empty else param.default
        # Python permits names such as "model_config" and "_value" that
        # collide with Pydantic internals. Aliases keep the public signature
        # intact while using safe, private-to-this-model field names.
        fields[f"argument_{len(fields)}"] = (annotation, Field(default=default, alias=pname))

    config = ConfigDict(extra=extra, validate_default=True)
    model_name = f"{getattr(func, '__name__', type(func).__name__)}Arguments"
    if extra == "allow":
        # Pydantic 2.7 accepts a typed extra annotation on a base class, but
        # rejects Field(init=False) for this reserved name in create_model.
        base = type("ExtraArguments", (BaseModel,), {
            "__module__": __name__,
            "__annotations__": {"__pydantic_extra__": GenericAlias(dict, (str, extra_annotation))},
            "model_config": config,
        })
        return create_model(model_name, __base__=base, **fields)
    return create_model(model_name, __config__=config, **fields)


def _parameters(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.pop("title", None)
    return schema


def build_parameters(func: Callable[..., Any]) -> dict[str, Any]:
    """Build complete JSON Schema, including nested types and constraints.

    Nullable parameters are required unless the Python signature has a default.
    Unsupported or unresolved annotations fail at registration instead of
    advertising an inaccurate schema to the model.
    """
    return _parameters(_build_argument_model(func))


def make_tool(
    func: Callable[..., Any],
    *,
    name: str | None = None,
    description: str | None = None,
) -> Tool:
    """Wrap a callable into a :class:`Tool` with a generated schema."""
    argument_model = _build_argument_model(func)
    return Tool(
        name=name or str(getattr(func, "__name__", type(func).__name__)),
        description=(description or inspect.getdoc(func) or "").strip(),
        func=func,
        parameters=_parameters(argument_model),
        is_async=inspect.iscoroutinefunction(func)
        or inspect.iscoroutinefunction(type(func).__call__),
        _argument_model=argument_model,
    )


def tool(
    name: str | None = None, description: str | None = None
) -> Callable[[Callable[..., Any]], Tool]:
    """Decorator that turns a function into a :class:`Tool`.

    Usage::

        @tool()
        def add(a: int, b: int) -> int:
            "Add two numbers."
            return a + b
    """

    def decorator(func: Callable[..., Any]) -> Tool:
        return make_tool(func, name=name, description=description)

    return decorator


class ToolRegistry:
    """A collection of tools an agent can call."""

    def __init__(self, tools: list[Tool | Callable[..., Any]] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for t in tools or []:
            self.register(t)

    def register(
        self,
        func: Callable[..., Any] | Tool,
        name: str | None = None,
        description: str | None = None,
    ) -> Tool:
        """Register a callable or pre-built :class:`Tool`. Returns the Tool."""
        t = func if isinstance(func, Tool) else make_tool(func, name=name, description=description)
        if name:
            t.name = name
        if description:
            t.description = description
        self._tools[t.name] = t
        return t

    def tool(
        self, name: str | None = None, description: str | None = None
    ) -> Callable[[Callable[..., Any]], Tool]:
        """Decorator form that also registers the tool."""

        def decorator(func: Callable[..., Any]) -> Tool:
            return self.register(func, name=name, description=description)

        return decorator

    def has(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> Tool:
        if name not in self._tools:
            raise ToolNotFoundError(name)
        return self._tools[name]

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def get_schemas(self) -> list[dict[str, Any]]:
        """Return all tool schemas in OpenAI / LiteLLM format."""
        return [t.to_schema() for t in self._tools.values()]

    async def execute(self, name: str, args: dict[str, Any]) -> ToolResult:
        """Execute a tool by name, capturing errors into the result."""
        tool = self.get(name)
        try:
            arguments = tool.validate_arguments(args)
        except ToolError as exc:
            return ToolResult(content=f"Error: {exc}", summary="Tool error", ok=False, error=str(exc))
        except Exception as exc:
            return ToolResult(
                content=f"Error: {exc}", summary="Execution failed", ok=False, error=str(exc)
            )
        return await self._invoke(tool, arguments)

    @staticmethod
    async def _invoke(tool: Tool, arguments: dict[str, Any]) -> ToolResult:
        """Invoke the same callable and typed arguments that passed validation."""
        try:
            if tool.is_async:
                result = tool.func(**arguments)
            else:
                result = await asyncio.to_thread(tool.func, **arguments)
            if inspect.isawaitable(result):
                result = await result
        except ToolError as exc:
            return ToolResult(content=f"Error: {exc}", summary="Tool error", ok=False, error=str(exc))
        except Exception as exc:  # tools must never crash the agent loop
            return ToolResult(
                content=f"Error: {exc}", summary="Execution failed", ok=False, error=str(exc)
            )
        text = str(result)
        return ToolResult(content=text, summary=text[:300], ok=True)
