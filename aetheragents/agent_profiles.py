"""Trusted Python factories for pinned agents in otherwise portable workflows."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from pathlib import Path
from threading import Lock
from typing import Any
from weakref import WeakSet

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .blueprints import AgentNode, Blueprint, ProfileId, ProfileRevision, build_blueprint
from .cli import _load_factory
from .core.agent import Agent
from .core.workflow import WorkflowGraph


class AgentProfile(BaseModel):
    """A public description and a private, synchronous zero-argument factory."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, str_strip_whitespace=True)

    id: ProfileId
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=400)
    revision: ProfileRevision
    factory: Callable[[], Agent] = Field(repr=False, exclude=True)

    @field_validator("factory")
    @classmethod
    def validate_factory(cls, factory: Callable[[], Agent]) -> Callable[[], Agent]:
        if inspect.iscoroutinefunction(factory) or inspect.iscoroutinefunction(
            type(factory).__call__
        ):
            raise ValueError("A profile factory must be synchronous.")
        try:
            inspect.signature(factory).bind()
        except (ValueError, TypeError) as exc:
            raise ValueError("Use a Python factory that accepts zero arguments.") from exc
        return factory


class ProfileCatalog:
    """Bind only profiles explicitly registered by the application owner."""

    def __init__(self, profiles: Sequence[AgentProfile] = ()):
        self._profiles: dict[str, AgentProfile] = {}
        self._instances: WeakSet[Agent] = WeakSet()
        self._lock = Lock()
        for profile in profiles:
            if not isinstance(profile, AgentProfile):
                raise TypeError("build_profiles() must return a list of AgentProfile objects.")
            if profile.id in self._profiles:
                raise ValueError("Profile IDs must be unique.")
            self._profiles[profile.id] = profile

    def metadata(self) -> list[dict[str, str]]:
        """Only these fields may be sent to an authenticated workspace."""
        return [
            p.model_dump(include={"id", "name", "description", "revision"})
            for p in self._profiles.values()
        ]

    def require(self, definition: Blueprint) -> None:
        """Validate the entire selection before constructing any agent."""
        for node in definition.nodes:
            if isinstance(node, AgentNode):
                profile = self._profiles.get(node.profile_id)
                if profile is None or profile.revision != node.profile_revision:
                    raise ValueError(
                        "Agent profile unavailable or changed. Select an available revision."
                    )

    def build(self, definition: dict[str, Any]) -> WorkflowGraph:
        """Create a separate instance for every selected node, including repeated profiles."""
        blueprint = Blueprint.model_validate(definition)
        self.require(blueprint)
        bindings: dict[str, Agent] = {}
        for node in blueprint.nodes:
            if isinstance(node, AgentNode):
                agent = self._profiles[node.profile_id].factory()
                if not isinstance(agent, Agent):
                    raise TypeError("A profile factory must return an Agent.")
                with self._lock:
                    if agent in self._instances:
                        raise ValueError("A profile factory must return a fresh Agent.")
                    self._instances.add(agent)
                # Use the node ID as the graph registry key so repeated selections
                # of one profile are independent and have stable checkpoint names.
                agent.name = node.id
                bindings[node.id] = agent
        # Profile IDs and revisions are already pinned in the definition itself.
        return build_blueprint(
            definition, agents=bindings, revision="profiles-v1" if bindings else ""
        )


def load_agent_profiles(path: str | Path) -> ProfileCatalog:
    """Execute a trusted local module and load its build_profiles() allowlist."""
    profiles = _load_factory(str(path), "build_profiles")()
    if not isinstance(profiles, (tuple, list)):
        raise TypeError("build_profiles() must return a list of AgentProfile objects.")
    return ProfileCatalog(profiles)
