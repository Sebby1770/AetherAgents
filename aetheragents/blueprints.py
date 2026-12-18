"""Compile a Studio definition into a WorkflowGraph, offline by default.

Blueprints describe text operations and pinned public profile references.
Only trusted Python callers can bind agents outside the portable definition.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .core.agent import Agent
from .core.workflow import WorkflowGraph, WorkflowNode
from .llm.mock import MockProvider

ENGINE_REVISION = "transforms-v1"
Operation = Literal["clean", "brief", "checklist", "keywords", "stats", "combine"]
NodeId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
# Bound each built-in result to keep repeated fan-in manageable. Python agents
# supplied by the caller control their own output limits.
_MAX_OUTPUT = 6000
_CUT = "\n[Output shortened]"
_WORD = re.compile(r"[^\W_]+(?:[’'-][^\W_]+)*")
_STOP = frozenset(
    "about after also and are before but can for from has have into its not our should "
    "that the their there these they this was were will with would you your".split()
)


class _Node(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    id: NodeId
    name: str = Field(min_length=1, max_length=80)


class BlueprintNode(_Node):
    operation: Operation
    description: str = Field(default="", max_length=500)
    depends_on: list[NodeId] = Field(default_factory=list, max_length=6)


ProfileId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
ProfileRevision = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")]


class AgentNode(_Node):
    """A pinned reference to a profile configured by the host."""

    operation: Literal["agent"]
    description: Literal[""] = ""
    depends_on: list[NodeId] = Field(default_factory=list, max_length=6)
    profile_id: ProfileId
    profile_revision: ProfileRevision


class Blueprint(BaseModel):
    """The portable, version-independent definition uploaded to Studio."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=400)
    prompt: str = Field(default="", max_length=4000)
    # A discriminated union would echo unknown operation values in API validation errors.
    nodes: list[BlueprintNode | AgentNode] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def validate_edges(self) -> Blueprint:
        graph = {node.id: node.depends_on for node in self.nodes}
        if len(graph) != len(self.nodes) or "input" in graph:
            raise ValueError("Give each agent a unique ID other than 'input'.")
        for dependencies in graph.values():
            if len(set(dependencies)) != len(dependencies) or set(dependencies) - graph.keys():
                raise ValueError("Choose each dependency once and only from this workflow.")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError("Remove the dependency cycle before publishing.") from exc
        return self


def _unique(lines: list[str]) -> list[str]:
    """Return the first occurrence of each nonblank line, preserving its spelling."""
    seen: dict[str, str] = {}
    for line in lines:
        line = line.strip()
        if line:
            seen.setdefault(line.casefold(), line)
    return list(seen.values())


def _frequencies(text: str) -> Counter[str]:
    return Counter(
        word for word in _WORD.findall(text.casefold()) if len(word) >= 3 and word not in _STOP
    )


def _brief(sentences: list[str]) -> str:
    """Select three sentences with the most recurring terms, preserving source order."""
    counts = _frequencies(" ".join(sentences))

    def score(index: int) -> int:
        return sum(counts[word] - 1 for word in _frequencies(sentences[index]))

    best = sorted(range(len(sentences)), key=score, reverse=True)[:3]
    return "\n".join(sentences[i] for i in sorted(best))


def _transform(operation: Operation, text: str) -> str:
    if operation == "clean":
        return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
    if operation == "stats":
        words = _WORD.findall(text)
        distinct = len({word.casefold() for word in words})
        lines = sum(bool(line.strip()) for line in text.splitlines())
        return (
            f"Words: {len(words)}\nDistinct words: {distinct}\n"
            f"Nonblank lines: {lines}\nCharacters: {len(text)}"
        )
    if operation == "keywords":
        ranked = _frequencies(text).most_common(8)
        return "\n".join(f"{word} × {count}" for word, count in ranked) or "No keywords found."
    if operation == "combine":
        return "\n\n".join(_unique(re.split(r"\n{2,}", text)))
    sentences = _unique(re.split(r"(?<=[.!?])\s+|[\r\n]+", text))
    if operation == "brief":
        return _brief(sentences)
    items = _unique(
        [re.sub(r"^(?:(?:[-*•]|\d+[.)])\s+)?(?:\[[ xX]\]\s+)?", "", line) for line in sentences]
    )
    return "\n".join(f"- [ ] {item}" for item in items) or "No checklist items found."


def _agent(node: BlueprintNode) -> Agent:
    guidance = f"\n\nGuidance · {node.description}" if node.description else ""
    limit = _MAX_OUTPUT - len(guidance)

    def respond(text: str) -> str:
        value = _transform(node.operation, text)
        if len(value) > limit:
            value = value[: limit - len(_CUT)] + _CUT
        return value + guidance

    return Agent(
        node.id, MockProvider(handler=lambda messages: respond(messages[-1].content or ""))
    )


class _BlueprintGraph(WorkflowGraph):
    def __init__(self, definition: Blueprint, bindings: Mapping[str, Agent], revision: str):
        self._recipe = definition.model_dump_json()
        if bindings or revision:
            # Even an agent named after its node can replace a built-in operation.
            self._recipe += json.dumps([sorted(bindings), revision], separators=(",", ":"))

        registry: dict[str, Agent] = {}
        nodes = []
        for node in definition.nodes:
            if node.id in bindings:
                agent = bindings[node.id]
            elif isinstance(node, AgentNode):
                raise ValueError(f"Profile node {node.id!r} requires a trusted Agent binding.")
            else:
                agent = _agent(node)
            if not isinstance(agent.name, str) or not agent.name.strip():
                raise ValueError(f"Agent for {node.id!r} needs a nonblank name.")
            # WorkflowGraph schedules by agent name. Register a shared instance
            # once so that it is serialized across all nodes that use it.
            if registry.setdefault(agent.name, agent) is not agent:
                raise ValueError(f"Different agents share the name {agent.name!r}.")
            nodes.append(
                WorkflowNode(
                    id=node.id,
                    agent=agent.name,
                    depends_on=tuple(node.depends_on),
                    prompt="\n\n".join("{" + source + "}" for source in node.depends_on)
                    or "{input}",
                )
            )
        super().__init__(registry, nodes)

    def _fingerprint(self, prompt: str) -> str:
        # Provider and tool configuration stays outside the checkpoint. The
        # caller's revision identifies the behavior of trusted Python agents.
        lineage = ENGINE_REVISION + super()._fingerprint(prompt) + self._recipe
        return hashlib.sha256(lineage.encode()).hexdigest()


def build_blueprint(
    definition: dict[str, Any],
    *,
    agents: Mapping[str, Agent] | None = None,
    revision: str = "",
) -> WorkflowGraph:
    """Validate a portable definition and return a fresh workflow graph.

    Run with graph.run(prompt) or await graph.arun(prompt). The definition's
    prompt is an editable example for the caller. It is never executed on load.

    Python callers can replace selected operations by mapping node IDs to
    trusted Agent instances. Set a nonblank revision and advance it whenever
    their behavior changes. Profile nodes always require a trusted binding.
    Replacements receive the same inputs as local operations. They control
    their own output limits and receive no output note.
    """
    blueprint = Blueprint.model_validate(definition)
    if agents is not None and not isinstance(agents, Mapping):
        raise TypeError("agents must map node IDs to Agent instances.")
    bindings = dict(agents) if agents is not None else {}
    known = {node.id for node in blueprint.nodes}
    for key, agent in bindings.items():
        if key not in known:
            raise ValueError(f"Unknown blueprint node ID {key!r}.")
        if not isinstance(agent, Agent):
            raise TypeError(f"Expected an Agent for node {key!r}.")
    if not isinstance(revision, str) or (bindings and not revision.strip()):
        raise ValueError("Use a nonblank revision string when binding agents.")
    return _BlueprintGraph(blueprint, bindings, revision)
