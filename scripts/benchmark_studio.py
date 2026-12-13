"""Exercise five live Studio runs and twenty HTTP readers against a disposable server."""

from __future__ import annotations

import asyncio
import json
import math
import secrets
import socket
import tempfile
import time
from collections.abc import Awaitable
from pathlib import Path

import httpx
import uvicorn

from aetheragents.server import create_app
from aetheragents.workspace import Identity, StudioSettings

RUNS = 5
VIEWERS = 20
BASE = "/studio/api/runs"


def p95(samples: list[float]) -> float | None:
    if not samples:
        return None
    return round(sorted(samples)[math.ceil(len(samples) * 0.95) - 1], 2)


def headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def measure(client: httpx.AsyncClient, operator: str, viewers: list[str]) -> dict:
    prompts = [f"Review checkout change {n}" for n in range(RUNS)]
    first_events: list[float] = []
    deliveries: list[float] = []
    journals: dict[str, list[dict]] = {}
    errors: list[str] = []
    opened: list[float] = []
    closed: list[float] = []

    async def submit(prompt: str) -> str:
        body = {
            "workflow_id": "release-plan",
            "prompt": prompt,
            "request_key": secrets.token_hex(16),
        }
        response = await client.post(BASE, json=body, headers=headers(operator))
        return response.raise_for_status().json()["id"]

    async def watch(run_id: str, prompt: str, token: str) -> None:
        path = f"{BASE}/{run_id}"
        start = time.perf_counter()
        journal: list[dict] = []
        auth = headers(token)
        async with client.stream("GET", path + "/events", headers=auth) as response:
            response.raise_for_status()
            opened.append(time.time() * 1000)
            async for line in response.aiter_lines():
                event = json.loads(line)
                if not journal:
                    first_events.append((time.perf_counter() - start) * 1000)
                deliveries.append(time.time() * 1000 - event["at"])
                if event["run_id"] != run_id or event["seq"] != len(journal) + 1:
                    raise ValueError("Unexpected run ID or noncontiguous event sequence")
                journal.append(event)
            closed.append(time.time() * 1000)
        if len(journal) != 10 or journal[0]["type"] != "started" or journal[-1]["type"] != "result":
            raise ValueError("Incomplete four-node workflow")
        if journals.setdefault(run_id, journal) != journal:
            raise ValueError("Viewers received different journals")
        state = (await client.get(path, headers=auth)).raise_for_status().json()
        output = journal[-1]["result"]["nodes"]["editor"]["result"]["output"]
        if (
            state["status"] != "completed"
            or state["seq"] != len(journal)
            or state["nodes"]["editor"]["output"] != output
            or prompt not in output
        ):
            raise ValueError("Editor output or terminal snapshot mismatch")

    submissions = await asyncio.gather(*(submit(p) for p in prompts), return_exceptions=True)
    jobs: list[Awaitable[None]] = []
    for i, result in enumerate(submissions):
        if isinstance(result, BaseException):
            errors.append(f"Run {i} failed to start: {result}")
        else:
            jobs.extend(watch(result, prompts[i], token) for token in viewers[i::RUNS])
    results = await asyncio.gather(*jobs, return_exceptions=True)
    errors.extend(str(outcome) for outcome in results if isinstance(outcome, BaseException))
    runs_overlap = len(journals) == RUNS and max(j[0]["at"] for j in journals.values()) < min(
        j[-1]["at"] for j in journals.values()
    )
    streams_overlap = (
        runs_overlap
        and len(opened) == len(closed) == VIEWERS
        and max(opened + [j[0]["at"] for j in journals.values()])
        < min(closed + [j[-1]["at"] for j in journals.values()])
    )
    if not runs_overlap:
        errors.append("Could not verify five overlapping execution intervals")
    if not streams_overlap:
        errors.append("Could not verify twenty overlapping HTTP streams during all five executions")

    return {
        "runs_observed": len(journals),
        "five_runs_overlapped": runs_overlap,
        "twenty_streams_overlapped": streams_overlap,
        "viewers_verified": results.count(None),
        "events_received": len(deliveries),
        "first_event_p95_ms": p95(first_events),
        "event_delivery_p95_ms": p95(deliveries),
        "failures": len(errors),
        "errors": errors,
    }


async def benchmark(database: Path) -> dict:
    operator = secrets.token_urlsafe()
    viewers = [secrets.token_urlsafe() for _ in range(VIEWERS)]
    grants = {
        token: Identity(workspace="bench", user=f"viewer-{i}", role="viewer")
        for i, token in enumerate(viewers)
    }
    grants[operator] = Identity(workspace="bench", user="launcher", role="operator")
    settings = StudioSettings(database=database, identities=grants, max_active=RUNS)
    app = create_app(
        {}, studio=True, studio_settings=settings, max_concurrency=RUNS, request_timeout_s=30
    )
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Studio stopped during startup")
                await asyncio.sleep(0.01)
            async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=40) as client:
                return await measure(client, operator, viewers)
        finally:
            server.should_exit = True
            await task


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="studio-benchmark-") as directory:
        report = asyncio.run(benchmark(Path(directory) / "studio.sqlite3"))
    print(json.dumps(report, indent=2))
    raise SystemExit(int(bool(report["failures"])))
