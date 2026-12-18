"""Run the local workflow console with ``python -m aetheragents.studio``."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .workspace import StudioSettings
from weakref import WeakSet

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import Agent, GraphEvent, Message, MockProvider, NodeResult, WorkflowGraph, WorkflowNode
from .cli import _load_factory
from .llm.base import LLMResponse
from .server import _close_stream, _error, _managed_response, _next_event, create_app


@dataclass(frozen=True)
class _Template:
    id: str
    name: str
    description: str
    prompt: str
    researcher: str
    analyst: str
    evidence: str
    criteria: str
    handoff: str


_TEMPLATES = (
    _Template(
        "research-brief",
        "Research brief",
        "Turn a research question into an evidence plan and a decision brief.",
        "Compare the benefits of on-device AI for small teams.",
        "Researcher",
        "Analyst",
        "Find a primary source and a comparison case. Record who produced each source, when, and what it measures.",
        "Define a baseline and two success measures. Identify a finding that would change the recommendation.",
        "Collect the two sources, check the measures, and revisit the initial question.",
    ),
    _Template(
        "release-plan",
        "Release plan",
        "Plan release milestones, review the risks and assemble a launch checklist.",
        "Plan a staged release of a new collaborative workspace.",
        "Planner",
        "Reviewer",
        "Split delivery into a pilot and a wider rollout. Assign an owner and an acceptance check to each stage.",
        "Name a rollback owner, record the last known good version, and set an observable stop condition.",
        "Review pilot evidence and the rollback procedure before approving wider rollout.",
    ),
    _Template(
        "incident-review",
        "Incident review",
        "Organize an incident timeline and turn open questions into follow-up actions.",
        "Review a spike in request latency after a service rollout.",
        "Investigator",
        "Analyst",
        "Record the first observed impact, the last healthy interval and the recovery timestamp. Associate each event with an observation.",
        "Compare affected and unaffected requests. Separate contributing factors from unconfirmed explanations.",
        "Assign an owner to each open question and define a check for the proposed corrective action.",
    ),
)

_DEPENDENCIES = {
    "intake": (),
    "researcher": ("intake",),
    "analyst": ("intake",),
    "editor": ("researcher", "analyst"),
}


def _catalog_entry(template: _Template) -> dict[str, Any]:
    nodes = (
        (
            "intake",
            "Intake",
            "Coordinator",
            "Clarifies the task and passes it to both specialists.",
        ),
        ("researcher", template.researcher, "Research", template.evidence),
        ("analyst", template.analyst, "Analysis", template.criteria),
        ("editor", "Editor", "Synthesis", template.handoff),
    )
    return {
        "id": template.id,
        "source": "demo",
        "name": template.name,
        "description": template.description,
        "prompt": template.prompt,
        "nodes": [
            {
                "id": key,
                "name": name,
                "role": role,
                "description": description,
                "depends_on": _DEPENDENCIES[key],
            }
            for key, name, role, description in nodes
        ],
    }


# Simulate local model latency so the running and parallel states are visible.
_STAGE_LATENCY_S = {"intake": 0.36, "researcher": 0.76, "analyst": 0.58, "editor": 0.62}


class _StudioProvider(MockProvider):
    def __init__(self, stage: str, respond: Callable[[str], str]) -> None:
        super().__init__(handler=lambda messages: respond(messages[-1].content or ""))
        self._stage = stage

    async def complete(self, messages: list[Message], **kwargs: Any) -> LLMResponse:
        await asyncio.sleep(_STAGE_LATENCY_S[self._stage])
        return await super().complete(messages, **kwargs)


def _build_graph(template: _Template) -> WorkflowGraph:
    def intake(text: str) -> str:
        return " ".join(text.split())

    def research(objective: str) -> str:
        return f"Evidence plan for “{objective}”\n{template.evidence}"

    def analyze(objective: str) -> str:
        return f"Review criteria for “{objective}”\n{template.criteria}"

    def edit(branch_outputs: str) -> str:
        return f"{template.name}\n\n{branch_outputs}\n\nNext action\n{template.handoff}"

    stages = (
        ("intake", intake, "{input}"),
        ("researcher", research, "{intake}"),
        ("analyst", analyze, "{intake}"),
        ("editor", edit, "{researcher}\n\n{analyst}"),
    )
    agents = [Agent(key, _StudioProvider(key, respond)) for key, respond, _ in stages]
    nodes = [
        WorkflowNode(id=key, agent=key, prompt=prompt, depends_on=_DEPENDENCIES[key])
        for key, _, prompt in stages
    ]
    return WorkflowGraph(agents, nodes, max_concurrency=2)


def _local_workflow(
    workflow_file: str | Path, factory: str
) -> tuple[dict[str, Any], Callable[[], WorkflowGraph]]:
    path = Path(workflow_file).expanduser().resolve()
    load = _load_factory(str(path), factory)
    instances: WeakSet[WorkflowGraph] = WeakSet()
    lock = threading.Lock()

    def new_graph() -> WorkflowGraph:
        # The CLI loader temporarily adds the factory directory to sys.path.
        with lock:
            graph = load()
            if not isinstance(graph, WorkflowGraph):
                raise TypeError(f"{factory}() must return a WorkflowGraph")
            if graph in instances:
                raise ValueError(f"{factory}() must create a fresh WorkflowGraph on every call")
            instances.add(graph)
            return graph

    def structure(graph: WorkflowGraph) -> list[tuple[str, str, tuple[str, ...]]]:
        return [(n.id, n.agent, n.depends_on) for n in graph.nodes]

    nodes = structure(new_graph())
    identity = hashlib.sha256(f"{path}\0{factory}".encode()).hexdigest()[:16]
    entry = {
        "id": f"local-{identity}",
        "source": "local",
        "revision": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "unknown",
        "name": path.stem.replace("_", " ").replace("-", " ").capitalize() or factory,
        "description": f"Local workflow from {factory}() in {path.name}.",
        "prompt": "",
        "nodes": [
            {
                "id": key,
                "name": key.replace("_", " ").replace("-", " ").capitalize(),
                "role": agent,
                "description": f"Runs the {agent} agent.",
                "depends_on": dependencies,
            }
            for key, agent, dependencies in nodes
        ],
    }

    def build() -> WorkflowGraph:
        graph = new_graph()
        if structure(graph) != nodes:
            raise ValueError("Workflow structure changed since Studio started")
        return graph

    return entry, build


def _local_event(event: GraphEvent) -> str:
    """Publish only the outcome fields shown by Studio for trusted local code."""

    def snapshot(node: NodeResult) -> dict[str, Any]:
        item: dict[str, Any] = {"status": node.status}
        if node.result is not None:
            item["result"] = {
                "output": node.result.output,
                "duration_s": node.result.duration_s,
                "usage": {"total_tokens": node.result.usage.total_tokens},
            }
        if node.status in {"failed", "blocked"}:
            item["error"] = (
                "The agent run failed."
                if node.status == "failed"
                else "A dependency did not complete."
            )
        return item

    payload: dict[str, Any] = {"type": event.type}
    if event.node_id is not None:
        payload["node_id"] = event.node_id
    if event.node is not None:
        payload["node"] = snapshot(event.node)
    if event.result is not None:
        payload["result"] = {"nodes": {k: snapshot(v) for k, v in event.result.nodes.items()}}
    return json.dumps(payload)


class StudioRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=4000)

    @field_validator("prompt")
    @classmethod
    def _nonblank(cls, prompt: str) -> str:
        if not prompt.strip():
            raise ValueError("Enter a workflow prompt.")
        return prompt


def _mount_studio(
    app: Any,
    host_auth: Callable,
    reserve: Callable[[], Callable[[], None]],
    timeout_s: float | None,
    workflow_file: str | Path | None,
    factory: str,
    settings: StudioSettings | None,
    agent_file: str | Path | None = None,
) -> None:
    from fastapi import Depends, HTTPException
    from fastapi.responses import StreamingResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.concurrency import run_in_threadpool

    from .agent_profiles import load_agent_profiles
    from .blueprint_api import mount_blueprints
    from .brief import mount_briefs
    from .discussion import mount_discussion
    from .durable import mount_runs
    from .insights import mount_insights
    from .release_api import mount_reviews
    from .simulation import mount_simulation
    from .test_lab import mount_test_lab
    from .workspace import StudioSettings, authorizer

    settings = settings or StudioSettings()
    authorize = authorizer(settings, host_auth)
    viewer = Depends(authorize("viewer"))
    operator = Depends(authorize("operator"))
    entries = []
    if workflow_file is not None:
        entries.append(_local_workflow(workflow_file, factory))
    entries.extend((_catalog_entry(t), partial(_build_graph, t)) for t in _TEMPLATES)
    workflows = {entry["id"]: (entry, build) for entry, build in entries}

    profiles = load_agent_profiles(agent_file) if agent_file is not None else None
    blueprints = mount_blueprints(app, settings, authorize, profiles)
    mount_runs(app, workflows, settings, authorize, timeout_s, reserve, blueprints)
    mount_reviews(app, settings, authorize, timeout_s, reserve)
    mount_discussion(app, settings, authorize)
    mount_simulation(app, settings, authorize)
    mount_briefs(app, settings, authorize)
    mount_insights(app, settings, authorize)
    mount_test_lab(app, settings, authorize)

    @app.get("/studio/api/workflows")
    async def catalog(person: Any = viewer) -> dict[str, Any]:
        return {
            "workflows": [
                entry
                for entry, _ in entries
                if settings.workflow_allowed(person.workspace, entry["id"])
            ]
            + await run_in_threadpool(blueprints.latest, person.workspace),
            "identity": person.model_dump(),
            "shared": settings.shared,
            "durable": True,
        }

    @app.post(
        "/studio/api/workflows/{workflow_id}/run",
        response_class=StreamingResponse,
        responses={200: {"content": {"application/x-ndjson": {"schema": {"type": "string"}}}}},
    )
    async def run(workflow_id: str, body: StudioRunRequest, person: Any = operator) -> Any:
        if workflow_id not in workflows or not settings.workflow_allowed(
            person.workspace, workflow_id
        ):
            raise HTTPException(status_code=404, detail="Unknown Studio workflow.")
        if settings.shared or settings.max_cost_usd is not None or settings.max_tokens is not None:
            raise HTTPException(403, "Use the workspace run API for scoped or budgeted runs.")
        if not settings.can_run(person.workspace):
            raise HTTPException(409, "An administrator has paused new runs.")
        entry, build = workflows[workflow_id]
        deadline = None if timeout_s is None else asyncio.get_running_loop().time() + timeout_s
        release = reserve()
        construction: asyncio.Task[WorkflowGraph] | None = None

        def release_capacity() -> None:
            def finished(task: asyncio.Task[WorkflowGraph]) -> None:
                # Observe exceptions even if the caller already disconnected.
                if not task.cancelled():
                    task.exception()
                release()

            if construction is None:
                release()
            elif construction.done():
                finished(construction)
            else:
                # Synchronous factory code can still be running after a timeout.
                construction.add_done_callback(finished)

        async def graph_events() -> AsyncIterator[GraphEvent]:
            nonlocal construction
            if entry["source"] == "local":
                construction = asyncio.create_task(run_in_threadpool(build))
                graph = await asyncio.shield(construction)
            else:
                graph = build()
            async with aclosing(graph.astream(body.prompt)) as stream:
                async for event in stream:
                    yield event

        async def events() -> AsyncIterator[str]:
            stream = graph_events()
            try:
                while True:
                    event = await _next_event(stream, deadline)
                    encoded = (
                        _local_event(event)
                        if entry["source"] == "local"
                        else event.model_dump_json()
                    )
                    yield encoded + "\n"
                    if event.type == "result":
                        return
            except Exception as exc:
                _, error = _error(exc)
                yield json.dumps({"type": "error", **error}) + "\n"
            finally:
                await _close_stream(stream)

        return _managed_response(events(), "application/x-ndjson", release_capacity)

    # Register API routes first. The static mount serves bundled UI assets only.
    app.mount(
        "/studio",
        StaticFiles(directory=Path(__file__).with_name("studio_ui"), html=True),
        name="studio",
    )


def create_studio_app(
    workflow_file: str | Path | None = None,
    *,
    factory: str = "build_workflow",
    agent_file: str | Path | None = None,
    settings: StudioSettings | None = None,
) -> Any:
    """Serve offline demos and optionally a trusted Python workflow and agent profiles."""
    from fastapi.responses import RedirectResponse

    app = create_app(
        {},
        studio=True,
        max_concurrency=4,
        request_timeout_s=30,
        studio_workflow_file=workflow_file,
        studio_factory=factory,
        studio_agent_file=agent_file,
        studio_settings=settings,
    )

    @app.get("/", include_in_schema=False)
    async def home() -> Any:
        return RedirectResponse("studio/")

    return app


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Serve AetherAgents Studio with offline demos and a local workflow."
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Interface to bind (default: 127.0.0.1)"
    )
    parser.add_argument("--port", type=int, default=8000, help="HTTP port (default: 8000)")
    parser.add_argument(
        "--workflow-file", help="Trusted Python file containing a WorkflowGraph factory"
    )
    parser.add_argument("--factory", help="Workflow factory name (default: build_workflow)")
    parser.add_argument(
        "--agent-file", type=Path, help="Trusted Python file defining build_profiles() for Builder"
    )
    parser.add_argument("--database", type=Path, help="SQLite file for runs and release reviews")
    parser.add_argument(
        "--identities", type=Path, help="Server-side JSON file mapping bearer keys to identities"
    )
    parser.add_argument(
        "--workspace",
        default="local",
        help="Workspace allowed to use trusted files and release integrations",
    )
    parser.add_argument("--evidence-file", type=Path, help="Recorded release evidence JSON")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable the configured read-only GitHub and telemetry sources",
    )
    parser.add_argument("--pilot-cases", type=Path, help="Frozen evaluation case labels in JSONL")
    parser.add_argument(
        "--pilot-observations", type=Path, help="Blinded pilot observations in JSONL"
    )
    parser.add_argument(
        "--shadow",
        action="store_true",
        help="Record a manual verdict before revealing a non-demo review",
    )
    parser.add_argument("--retention-days", type=int, default=30)
    parser.add_argument("--max-tokens", type=int)
    parser.add_argument("--max-cost-usd", type=float)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.factory and not args.workflow_file:
        parser.error("--factory requires --workflow-file")
    if args.agent_file and args.workspace != "local" and not args.identities:
        parser.error("A non-local --workspace for --agent-file requires --identities.")
    try:
        import fastapi  # noqa: F401
        import uvicorn
    except ImportError:
        parser.exit(
            2,
            "Studio requires the server extra. Install with pip install 'aetheragents[server]'.\n",
        )
    try:
        from .workspace import StudioSettings

        if args.host not in ("127.0.0.1", "localhost", "::1") and not args.identities:
            parser.error("Use --identities when listening outside loopback.")
        live = None
        if args.live:
            from .release_sources import LiveSource

            live = LiveSource.from_env()
            if live is None or os.getenv("AETHER_RELEASE_WORKSPACE") != args.workspace:
                parser.error(
                    "Configure live sources and set AETHER_RELEASE_WORKSPACE to --workspace."
                )
        default_db = "team.sqlite3" if args.identities else "studio.sqlite3"
        settings = StudioSettings(
            database=args.database
            or Path.home() / ".local" / "share" / "aetheragents" / default_db,
            identity_file=args.identities,
            source_workspace=args.workspace,
            workflow_workspace=args.workspace,
            live_source=live,
            pilot_cases=args.pilot_cases,
            pilot_observations=args.pilot_observations,
            recorded_file=args.evidence_file,
            retention_days=args.retention_days,
            max_cost_usd=args.max_cost_usd,
            max_tokens=args.max_tokens,
            shadow=args.shadow,
        )
        app = create_studio_app(
            args.workflow_file,
            factory=args.factory or "build_workflow",
            agent_file=args.agent_file,
            settings=settings,
        )
    except Exception as exc:
        parser.exit(2, f"Studio could not start: {exc}\n")
    host = f"[{args.host}]" if ":" in args.host else args.host
    print(f"AetherAgents Studio: http://{host}:{args.port}/studio/", flush=True)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
