# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Studio Test lab** saves versioned input cases and checks agent outputs
  against recorded runs. Compare with a baseline, inspect regressions, copy
  report links or create a test from a completed run. The Python SDK and
  command line also support portable suites.
- **Execution replay** shows concurrent stages, their inputs and recorded
  outputs, including recovery attempts and cancellations. Test reports open
  replay and comparison on the checked stage.
- **Server agents** let operators use registered Python agents in Builder.
  Workflows pin profile revisions. The host manages provider configuration
  and accounts for usage in mixed workflows.
- **Workflow builder** opens by default in Studio. Compose local text operations
  on an editable graph, save immutable versions, restore drafts, run a pinned
  version and copy or download stage output. Release review remains at `#review`.
- **Portable workflows** support JSON import, Python export and trusted agent
  bindings in `build_blueprint`. Checkpoints track the definition and revision.
- **Run comparison** highlights prompt and output changes by stage, including
  differences in timing, token counts and reported costs.
- **Workspace insights** reports outcomes and activity over seven or thirty
  days with usage coverage and links to failed runs.
- **Release trends** show cumulative error rates, exact interval counts and the
  first threshold crossing with sufficient traffic. Optional time series
  are checked against both arms of the aggregate evidence.
- **Scenario simulation** tests error counts, freshness and check status
  against the saved policy without modifying a review. JSON replays run
  without external connectors or model calls.
- **Review collaboration** adds version-specific discussions, offline HTML
  briefs and keyboard search for releases, pages, agents and workflow runs.
- **AetherAgents Studio** includes a release review desk, evidence and policy
  inspection, version comparison, a reviewer inbox and workspace operations.
  Four synthetic cases and three workflow templates run offline.
- **Durable runs** persist checkpoints and ordered events with SQLite. Workers
  recover compatible jobs after a restart. Browsers can reconnect or cancel,
  inspect the execution timeline and download results.
- **Workspace controls** include scoped identities, optional OIDC access tokens,
  separate operator and approver roles, retention, budgets and audit events.
- **Sandbox approvals** bind an exact payload to a version and reviewer.
  Receipt recovery uses an independent local ticket store. Tool approval hooks
  now receive validated arguments with defaults, await async decisions and
  require an explicit unmodified approval.
- **Release evaluation** includes read-only GitHub and telemetry inputs, shadow
  decisions, replayable case exports, optional bounded model explanations,
  a blinded four-arm scorer and a reproducible HTTP load check.

- **Workflow event streams**: `WorkflowGraph.astream` emits detached lifecycle
  snapshots and saves checkpoints before terminal node events. Closing the stream
  cancels and drains unfinished tasks; concurrent use of one graph is rejected.
- **Operational CLI**: workflow run/resume/dry-run and NDJSON events; agent
  session persistence, streaming, JSON output and trace files; isolated concurrent
  eval cases, timeouts, stop-on-fail and machine-readable reports.
- **Async evaluation**: `arun_cases` supports isolated factories, bounded
  concurrency and per-case deadlines. New exact-output, successful-tool, token
  and cost assertions complement latency, token and measured-cost summaries.
- **Completion accounting**: captured per-response usage and costs, run IDs and
  elapsed time. Mixed-model runs and budgets sum the correct model prices;
  missing token totals are normalized and invalid budgets/rates rejected early.
- **HTTP runtime controls**: optional Bearer authentication, discovery of tools
  and limits, request timeouts, bounded admission and structured errors. Failed
  streams terminate with an SSE error event instead of silently truncating.
- **Dependency workflows**: `WorkflowGraph` and `WorkflowNode` run a validated
  directed acyclic graph with bounded concurrency, per-node timeouts, dependency
  output templates and actual dependency diagrams. Independent branches keep
  running after a failure; descendants of failed nodes are marked blocked.
- **Checkpoint recovery**: atomic JSON checkpoints retain completed node results.
  Resume validates the graph definition and input, reuses successful nodes, and
  reruns unfinished work. Cancellation drains active tasks before returning.
- **Bounded teams**: `parallel`, `map_reduce`, and `consensus` accept
  `max_concurrency`, preserve result order, and cancel and drain peers on failure.
- Offline workflow recovery example and a guide covering checkpoint boundaries,
  failure states, side-effect idempotency and recovery limitations.

### Fixed

- Reload trusted Python factories from current source after same-size edits within a single second.
- Tool schemas now derive from Pydantic argument models, preserving nested types,
  nullable required parameters, enums and constraints. Execution validates
  arguments before invoking user code, including cached and timed tool paths.
- Synchronous tools run outside the event loop. Parallel async tools are cancelled
  and drained when a sibling fails or the parent run is cancelled.
- Output guardrails run before text reaches streaming consumers. Guarded text is
  also used in result and session history. Structured-output retries no longer
  stream invalid candidate answers.
- Model/validation failures and abandoned runs no longer append turns to memory.
  Session writes are atomic; an autosave failure rolls back the newly appended
  session history. Session/result messages no longer share mutable instances.
- Memory windows are enforced, zero-result recall returns no entries, and copied
  metadata prevents callers from mutating stored memory.
- Ordered workflows validate their entire plan before model calls; blackboard
  substitution no longer recursively interprets generated text as a template.
- Retry and fallback wrappers preserve native streaming and only retry before
  the first event. Malformed LiteLLM tool arguments raise a provider error instead
  of silently substituting empty arguments and executing function defaults.
- CI installs HTTP test dependencies so server tests run, and builds and smoke-tests
  the core wheel outside the source checkout. Source distributions include guides
  and runnable examples; package license metadata uses SPDX.

### Compatibility
- Package version prepared as **0.10.0**; the core still depends only on Pydantic.
- Incorrect tool argument types that previously reached user functions now return
  validation errors. Guarded and structured text is buffered until validation.
- Checkpoints recover at node boundaries, not individual tool transactions. An
  interrupted node may repeat side effects when resumed.

## [0.9.0] - 2026-09-28

Conditional workflows, a team cost cap, consensus quorum, and result diffs.

### Added
- **Workflow conditions**: a step may set `when` and optional `equals`. The
  step runs only when that blackboard key is present and, if `equals` is set,
  its rendered value matches. Skipped agent names are returned on
  `WorkflowResult.skipped`.
- **Prompt fill**: `{key}` in a workflow prompt is replaced from the blackboard
  before the agent runs.
- **Team budget**: `workflow(..., max_cost_usd=)` stops before the next step
  once estimated spend reaches the cap. Completed steps are kept.
  `stopped` is `"budget"` and `spent_usd` is the total. Unknown models count
  as zero.
- **Consensus quorum**: `consensus(..., min_agreement=0.5)` still returns the
  winning answer. `quorum` is true only when the share of matching answers
  meets the threshold.
- **Result diff**: `diff_results(left, right)` reports whether the output
  changed, which tool names were added or removed, and the estimated cost
  delta.

### Changed
- Package version bumped to **0.9.0**.
- Core dependency remains **pydantic only**.

## [0.8.0] - 2026-09-28

Team coordination: provider fallback, a shared blackboard, cached tools,
majority consensus, and saved workflows.

### Added
- **Fallback provider**: `FallbackProvider([primary, secondary])` tries each
  provider in order. Only `ProviderError` (or a custom `retry_on` tuple)
  advances to the next provider. `attempts` and `last_provider` record the
  last call.
- **Blackboard**: `Blackboard` is a thread-safe JSON-safe key/value store.
  `board.bind(agent)` adds `blackboard_read` and `blackboard_write` tools.
  Keys are short identifiers; values are copied on read and write.
- **Tool cache**: `ToolCache.wrap(tool)` / `wrap_all(tools)` memoises a tool
  by name and canonical arguments. `hits` and `misses` count lookups.
- **Consensus**: `Orchestrator.consensus(prompt, names=..., judge=...)` runs
  agents in parallel. The most common stripped answer wins; ties follow
  agent order. A judge that replies `PICK: <agent>` on the first line can
  override the vote. A bad verdict falls back to the majority.
- **Workflow**: `Orchestrator.workflow(prompt, steps, blackboard=...)` runs
  agents in order, feeding each output to the next. A step may set `prompt`
  and `save_as`. Saved text is returned on the result and stored on the
  blackboard when one is passed.
- Example: `examples/consensus_team.py`.

### Changed
- Package version bumped to **0.8.0**.
- Core dependency remains **pydantic only**.

## [0.7.0] - 2026-08-18

Supervisor loop, session compact, HTML traces, safer breaker, and JSON eval.

### Added
- **Supervisor loop**: `Orchestrator.supervise(prompt, worker, critic, max_rounds=2)`
  runs a worker, then a critic that must reply with first line `ACCEPT` or
  `REVISE: <notes>`. On revise, the worker is re-prompted with the notes.
  Returns a `SuperviseResult` (`accepted`, `rounds`, `final` AgentResult).
- **Session compact**: `Session.compact(keep_last=4)` keeps all system
  messages plus the last N user/assistant turns (tool messages stay with
  their turn).
- **HTML traces**: `AgentResult.to_trace_html()` / `write_trace_html(path)`
  emit a self-contained HTML dump of steps, tool names and outputs (HTML-
  escaped). CLI: `aetheragents trace run.json` and
  `aetheragents run ... --html-trace out.html`.
- **Eval JSON shape**: `EvalCase.expect_json` requires the output to parse as
  a JSON object or array; optional `expect_json_keys` must be present on
  objects. `aetheragents eval cases.jsonl --html report.html` writes the
  existing self-contained report.
- **CLI agent file**: `aetheragents run --agent-file examples/quickstart.py
  --factory build_agent "prompt"` imports a user module and calls a factory
  that returns an `Agent` (default factory name: `build_agent`).
- **Rate limiter**: `RateLimitedProvider(inner, min_interval_s=0.0)` sleeps
  between calls. Inject `clock=` and `sleep=` for tests.

### Changed
- **Circuit breaker** state transitions (increment / open / reset) and the
  open-check are guarded by a `threading.Lock` so concurrent `complete`
  calls cannot lose failure counts.
- Package version bumped to **0.7.0**.
- Core dependency remains **pydantic only**.

## [0.6.0] - 2026-08-18

Richer offline eval, agent handoff, circuit breakers, and tool timeouts.

### Added
- **Richer eval**: `EvalCase` now supports `expect_not_contains`, `expect_tool`
  (tool name must appear in the result trace) and optional `expect_regex`.
  `load_cases(path)` reads JSONL. `EvalReport.to_html()` / `write_html(path)`
  emit a self-contained HTML report (no CDN). CLI:
  `aetheragents eval cases.jsonl` (MockProvider demo agent; exit 1 if any fail).
- **Handoff**: `Orchestrator.handoff(prompt, from_name, to_name)` runs the
  source agent, then feeds its output to the destination with a short
  system/user handoff prefix. Returns a `HandoffResult` with both legs.
- **Circuit breaker**: `CircuitBreakerProvider(inner, failure_threshold=3,
  reset_after=30.0)` wraps any `LLMProvider`. After N consecutive failures
  further calls raise `CircuitOpenError` until the cooldown elapses. Inject
  `clock=` for tests. No new dependencies.
- **Tool timeouts**: `Agent(..., tool_timeout_s=...)` times out individual
  tool calls (thread + join for sync, `asyncio.wait_for` for async) and
  returns a `ToolResult` error string instead of killing the process.
- **Replay**: `Session.replay_prompt()` returns the last user message;
  `agent.replay(session)` (or an explicit `prompt=`) re-runs it against the
  current tools.
- Example cases: `examples/eval_cases.jsonl`.

### Changed
- Package version bumped to **0.6.0**.
- Core dependency remains **pydantic only**.

## [0.5.0] - 2026-07-19

Orchestration power, safety rails, offline eval, and a first-class CLI.

### Added
- **Budget caps**: `Agent(..., max_cost_usd=0.05)` or per-run
  `agent.run(prompt, max_cost_usd=...)`. Raises `BudgetExceeded` when the
  estimated spend crosses the cap. Unknown models (e.g. default MockProvider)
  treat cost as `0` so offline demos keep working.
- **Debate orchestration**: `Orchestrator.debate(prompt, agents=..., rounds=2,
  synthesizer=...)` — multi-round discussion with an optional final synthesizer.
- **Map-reduce orchestration**: `Orchestrator.map_reduce(prompt, worker_names,
  reducer_name)` — parallel workers, then a reducer over concatenated outputs.
- **Human-in-the-loop tool approval**: `Agent(..., tool_approval=fn)` where
  `fn(tool_name, args) -> bool`. Denied tools return
  `"User denied tool execution"` without crashing the loop.
- **Session fork**: `session.fork(name=...)` deep-copies history for branching
  conversations without mutating the parent.
- **Trace export**: `result.to_trace_dict()` / `result.export_trace(path)` for
  JSON debugging of steps, messages, usage and cost.
- **Mermaid team diagram**: `orchestrator.to_mermaid()` renders agents as a
  flowchart for docs.
- **Parallel tool execution**: `Agent(..., parallel_tools=True)` runs multiple
  tool calls from one model step via `asyncio.gather`.
- **Offline eval harness**: `aetheragents.eval.run_cases(agent, cases)` with
  `expect_contains` assertions; returns an `EvalReport`.
- **CLI** (`aetheragents` console script):
  - `aetheragents version`
  - `aetheragents run --agent demo "hello"` (MockProvider offline demo)
  - `aetheragents doctor` (reports which optional extras are installed)
- New offline tests: budget, debate/map-reduce, tool approval, session fork,
  trace export, CLI, mermaid, parallel tools, eval.

### Changed
- Package version bumped to **0.5.0**.
- Core dependency remains **pydantic only**.

## [0.4.0] - 2026-07-05

Ships the remaining v0.3 roadmap: SSE streaming over HTTP, per-model cost
estimation, guardrails, and sandboxed file tools.

### Added
- **SSE streaming endpoint**: the FastAPI server now serves
  `POST /agents/{name}/stream`, emitting the agent's live event stream as
  Server-Sent Events (`delta`, `step`, `result`). The `run` endpoint response
  now also includes `model` and `cost_usd`.
- **Cost estimation** (`aetheragents.costs`): `estimate_cost(model, usage)`
  with a longest-prefix price table (current Anthropic rates; other providers
  approximate), `register_model_cost()` for overrides, and provider-prefix
  normalisation (`anthropic.`, `litellm:`, ...). `AgentResult` gained `model`
  and a `cost_usd` property; unknown models yield `None`, never zero.
- **Guardrails** (`aetheragents.core.guardrails`): input/output hooks on
  `Agent` (`input_guardrails=` / `output_guardrails=`). A guardrail is any
  `(str) -> str` callable; raise `GuardrailError` to block. Built-ins:
  `max_length`, `blocklist`, `redact`. Input guards run before the model is
  called; output guards run on the final answer before structured parsing.
- **Sandboxed file tools** (`aetheragents.tools.file_tools(root, readonly=)`):
  `read_file` / `write_file` / `list_files` confined to a root directory with
  canonical-path traversal protection (rejects `..`, absolute paths and
  symlink escapes) and size caps.
- 29 new offline tests (105 total), including real FastAPI TestClient coverage
  of the run and SSE endpoints.

### Changed
- `AnthropicProvider` default model updated to `claude-opus-4-8` (current
  Anthropic default recommendation).

### Fixed
- The FastAPI endpoints previously rejected request bodies with 422: the
  request model was defined in a closure, unresolvable under postponed
  annotation evaluation, so FastAPI treated the body as a query parameter.
  `RunRequest` now lives at module level.

## [0.3.0] - 2026-07-04

This release ships every item from the v0.2 roadmap: streaming, structured
output, built-in tools, persistent sessions and an Anthropic-native provider —
plus automatic retries.

### Added
- **Streaming** end to end:
  - `LLMProvider.stream()` yielding `StreamEvent`s (`delta` fragments followed
    by a single `done` carrying the full `LLMResponse`), with a non-streaming
    fallback in the base class so every provider supports it.
  - Native streaming in `MockProvider` (deterministic word-by-word) and
    `LiteLLMProvider` (true network streaming with chunked tool-call
    aggregation).
  - `Agent.astream()` — the agent loop as a live `AgentEvent` stream
    (`delta` / `step` / `result`). `Agent.arun()` is now built on top of it, so
    tool-calling, memory and sessions behave identically in both forms.
- **Structured output**: `agent.run(prompt, response_model=MyModel)` parses the
  final answer into a Pydantic model (available as `AgentResult.parsed`). The
  JSON schema is injected into the system prompt; schema-violating answers are
  fed back to the model up to `structured_retries` times before
  `StructuredOutputError` is raised. Includes tolerant `extract_json()`
  (code fences, JSON embedded in prose).
- **Persistent sessions** (`aetheragents.core.session.Session`): conversation
  history that spans multiple `run()` calls and, with a `path`, survives
  process restarts via human-readable JSON. Autosaves after each run by
  default; tool turns are recorded too.
- **Anthropic-native provider** (`AnthropicProvider`): talks to Claude models
  through the official SDK (optional `[anthropic]` extra) with full tool-use
  support — system-prompt lifting, `tool_use`/`tool_result` block conversion
  and usage mapping. Conversion helpers are pure functions with offline tests;
  a `client` can be injected for testing or custom transports.
- **Automatic retries** (`RetryingProvider`): wraps any provider with
  exponential backoff on transient failures; configurable `max_retries`,
  delays and retryable exception types.
- **Built-in tools** (`aetheragents.tools`): `calculator` (whitelisted-AST
  arithmetic — never `eval`), `utc_now`, and `http_get` (http/https only, size
  and time capped). `builtin_tools()` returns them ready to register.
- 40 new offline unit tests (75 total) covering streaming, structured output,
  sessions, built-in tools, the Anthropic provider and retries.
- New runnable example: `examples/streaming_and_structured.py`.

### Changed
- `AgentResult` gained a `parsed` field for structured output.
- The FastAPI server now reports the real package version.
- `Agent.run()`/`arun()` accept `session=`, `response_model=` and
  `structured_retries=` keyword arguments.
- When both a `Session` and a `MemoryManager` are configured, the session now
  owns the verbatim conversation history and memory contributes only semantic
  recall — previously the previous turns could be sent to the model twice.

## [0.2.0] - 2026-06-23

The first functional release. The repository previously contained only a
skeleton (a basic memory manager and a tool registry with no schema generation,
and no agents at all). This release turns AetherAgents into a working,
testable multi-agent framework.

### Added
- **Agents** (`aetheragents.core.agent`): a full reasoning loop over a provider,
  tools and memory, returning a structured `AgentResult` with a step trace and
  token usage. Sync `run()` and async `arun()`, configurable `max_steps`.
- **Multi-agent orchestration** (`aetheragents.core.orchestrator`):
  `Orchestrator` with `sequential`, `parallel` and `route` patterns, plus a
  `keyword_router` helper.
- **Agent-as-tool delegation** via `Agent.as_tool()`, enabling manager/worker
  agent hierarchies.
- **Provider abstraction** (`aetheragents.llm`): `LLMProvider` interface,
  `LLMResponse`/`Usage` models, a deterministic offline `MockProvider`, and a
  `LiteLLMProvider` for 100+ real models (optional dependency).
- **Message primitives** (`aetheragents.core.messages`): `Message`, `Role`,
  `ToolCall` with OpenAI/LiteLLM wire-format serialisation.
- **`@tool` decorator and JSON-Schema generation** from function signatures and
  type hints, including PEP 604 unions and optional/required detection.
- **Pluggable memory backends**: dependency-free `InMemoryVectorStore`
  (term-frequency cosine similarity) as the default, with an optional
  `ChromaVectorStore`.
- **Optional FastAPI server** (`aetheragents.server.create_app`) exposing agents
  over HTTP.
- **Optional OpenTelemetry tracing** (`aetheragents.telemetry`) — a no-op by
  default with zero overhead.
- **Exception hierarchy** (`aetheragents.core.errors`) rooted at `AetherError`.
- **Test suite**: 35 offline unit tests covering tools, memory, providers,
  agents, orchestration, config and messages.
- **Examples**: `examples/quickstart.py` and `examples/research_team.py`, both
  runnable offline.
- **CI**: GitHub Actions running ruff + pytest on Python 3.10–3.13.
- Project metadata: MIT `LICENSE`, `.gitignore`, ruff/mypy/pytest configuration,
  and a comprehensive `README.md`.

### Changed
- **Slimmed the dependency footprint**: the core now depends only on `pydantic`.
  `litellm`, `chromadb`, `fastapi`/`uvicorn` and OpenTelemetry moved to opt-in
  `[project.optional-dependencies]` extras (`litellm`, `chroma`, `server`,
  `telemetry`, `all`, `dev`).
- **`ToolRegistry`** now introspects function signatures to produce real
  parameter schemas (previously every tool advertised empty parameters), returns
  richer `ToolResult`s (`ok`/`error`), and supports a decorator form.
- **`MemoryManager`** no longer hard-imports ChromaDB at module load, supports a
  pluggable `VectorStore`, a configurable short-term window and friendly
  `remember`/`recall` aliases.
- **`config.py`** loads from environment variables without requiring
  `pydantic-settings`, exposes `Settings.from_env()` and a cached
  `get_settings()`.

### Fixed
- The package is now importable without `litellm`, `chromadb` or
  `pydantic-settings` installed (previously `import aetheragents` could fail).

[Unreleased]: https://github.com/Sebby1770/AetherAgents/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/Sebby1770/AetherAgents/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/Sebby1770/AetherAgents/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/Sebby1770/AetherAgents/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/Sebby1770/AetherAgents/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Sebby1770/AetherAgents/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Sebby1770/AetherAgents/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Sebby1770/AetherAgents/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Sebby1770/AetherAgents/releases/tag/v0.2.0
