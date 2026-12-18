"""Opt in with python -m aetheragents.studio --agent-file examples/studio_agents.py."""

import re

from aetheragents import Agent, MockProvider, max_length
from aetheragents.agent_profiles import AgentProfile

_COMMITMENT = re.compile(r"\b(?:will|must|needs? to|to do|todo|action)\b", re.IGNORECASE)


def _actions(text: str) -> str:
    lines = re.split(r"(?<=[.!?])\s+|[\r\n]+", text)
    selected = dict.fromkeys(line.strip() for line in lines if _COMMITMENT.search(line))
    return "\n".join(f"- {line}" for line in selected) or "No explicit commitments found."


def action_finder() -> Agent:
    provider = MockProvider(handler=lambda messages: _actions(messages[-1].content or ""))
    return Agent("finder", provider, output_guardrails=[max_length(6000)])


def build_profiles() -> list[AgentProfile]:
    return [
        AgentProfile(
            id="action-items",
            name="Action finder",
            description="Extract sentences with explicit commitments such as “will” and “must”. Runs offline.",
            revision="v1",
            factory=action_finder,
        )
    ]
