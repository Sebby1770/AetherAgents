"""CLI integration exercises real factories, persistence and structured output."""

import json
import sys

from aetheragents.cli import main


def workflow_file(tmp_path, *, failing=False):
    path = tmp_path / "workflow.py"
    response = "raise RuntimeError('offline failure')" if failing else "return 'finished'"
    path.write_text(
        "from aetheragents import Agent, MockProvider, WorkflowGraph\n"
        f"def reply(messages):\n    {response}\n"
        "def build_workflow():\n"
        "    return WorkflowGraph([Agent('writer', MockProvider(handler=reply))], "
        "[{'id': 'draft', 'agent': 'writer'}])\n"
    )
    return path


def test_workflow_json_and_checkpoint_resume(tmp_path, capsys):
    path = workflow_file(tmp_path)
    checkpoint = tmp_path / "run.json"
    args = ["workflow", "go", "--workflow-file", str(path), "--checkpoint", str(checkpoint), "--json"]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True
    assert result["outputs"] == {"draft": "finished"}
    saved = checkpoint.read_bytes()
    # A new factory that would fail cannot affect an already completed node.
    workflow_file(tmp_path, failing=True)
    assert main(args + ["--resume"]) == 0
    assert json.loads(capsys.readouterr().out)["outputs"] == {"draft": "finished"}
    assert checkpoint.read_bytes() == saved


def test_workflow_events_are_parseable_ndjson(tmp_path, capsys):
    path = workflow_file(tmp_path)
    assert main(["workflow", "go", "--workflow-file", str(path), "--events"]) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["type"] for event in events] == ["started", "node_started", "node_completed", "result"]


def test_workflow_dry_run_never_calls_agents_or_writes_checkpoint(tmp_path, capsys):
    path = workflow_file(tmp_path, failing=True)
    checkpoint = tmp_path / "not-created.json"
    assert main(["workflow", "--workflow-file", str(path), "--dry-run", "--checkpoint", str(checkpoint)]) == 0
    assert "flowchart TD" in capsys.readouterr().out
    assert not checkpoint.exists()


def test_workflow_failure_exit_status_and_error_frame(tmp_path, capsys):
    path = workflow_file(tmp_path, failing=True)
    assert main(["workflow", "go", "--workflow-file", str(path), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert not data["ok"]
    assert "offline failure" in data["failures"]["draft"]


def test_workflow_validation_errors_are_readable(tmp_path, capsys):
    path = workflow_file(tmp_path)
    assert main(["workflow", "go", "--workflow-file", str(path), "--resume"]) == 2
    assert "--checkpoint" in capsys.readouterr().err
    assert main(["workflow", "--workflow-file", str(path)]) == 2
    assert "prompt" in capsys.readouterr().err
    path.write_text("def build_workflow():\n    return 42\n")
    assert main(["workflow", "go", "--workflow-file", str(path)]) == 2
    assert "WorkflowGraph" in capsys.readouterr().err


def test_run_session_roundtrip_with_json_and_traces(tmp_path, capsys):
    path = tmp_path / "agent.py"
    path.write_text(
        "from aetheragents import Agent, MockProvider\n"
        "def build_agent():\n"
        "    return Agent('remember', MockProvider(handler=lambda messages: "
        "' | '.join(m.content for m in messages if m.role.value == 'user')))\n"
    )
    session = tmp_path / "session.json"
    trace = tmp_path / "trace.json"
    html = tmp_path / "trace.html"
    args = ["run", "--agent-file", str(path), "--session", str(session), "--json"]
    assert main(args + ["first"]) == 0
    assert json.loads(capsys.readouterr().out)["output"] == "first"
    assert main(args + ["second", "--trace", str(trace), "--html-trace", str(html)]) == 0
    output = capsys.readouterr()
    data = json.loads(output.out)
    assert data["output"] == "first | second"
    assert json.loads(trace.read_text())["output"] == data["output"]
    assert "wrote JSON trace" in output.err
    assert "<html" in html.read_text()
    assert len(json.loads(session.read_text())["messages"]) == 4


def test_run_stream_and_trace(tmp_path, capsys):
    trace = tmp_path / "trace.json"
    assert main(["run", "hello", "--stream", "--trace", str(trace)]) == 0
    output = capsys.readouterr()
    assert output.out.strip() == "[demo] You said: hello"
    assert "wrote JSON trace" in output.err


def test_provider_error_has_exit_code_without_traceback(tmp_path, capsys):
    path = tmp_path / "agent.py"
    path.write_text(
        "from aetheragents import Agent, MockProvider, ProviderError\n"
        "def fail(messages):\n    raise ProviderError('provider unavailable')\n"
        "def build_agent():\n    return Agent('a', MockProvider(handler=fail))\n"
    )
    assert main(["run", "go", "--agent-file", str(path)]) == 1
    error = capsys.readouterr().err
    assert "provider unavailable" in error
    assert "Traceback" not in error


def test_factory_sibling_imports_and_sys_path_cleanup(tmp_path, capsys):
    (tmp_path / "aether_test_helper.py").write_text("ANSWER = 'from sibling'\n")
    path = tmp_path / "agent.py"
    path.write_text(
        "from aetheragents import Agent, MockProvider\n"
        "def build_agent():\n"
        "    from aether_test_helper import ANSWER\n"
        "    return Agent('a', MockProvider([ANSWER]))\n"
    )
    before = sys.path[:]
    try:
        assert main(["run", "go", "--agent-file", str(path)]) == 0
        assert "from sibling" in capsys.readouterr().out
        assert sys.path == before
    finally:
        sys.modules.pop("aether_test_helper", None)


def test_machine_output_excludes_factory_and_tool_prints(tmp_path, capsys):
    path = tmp_path / "noisy.py"
    path.write_text(
        "from aetheragents import Agent, MockProvider, WorkflowGraph\n"
        "print('import diagnostic')\n"
        "def speak():\n    print('tool diagnostic')\n    return 'ok'\n"
        "def build_agent():\n"
        "    print('factory diagnostic')\n"
        "    return Agent('a', MockProvider([[('speak', {})], 'answer']), tools=[speak])\n"
        "def build_workflow():\n"
        "    return WorkflowGraph([build_agent()], [{'id':'task','agent':'a'}])\n"
    )
    assert main(["run", "go", "--agent-file", str(path), "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["output"] == "answer"
    assert "factory diagnostic" in captured.err
    assert "tool diagnostic" in captured.err
    assert main(["workflow", "go", "--workflow-file", str(path), "--events"]) == 0
    captured = capsys.readouterr()
    events = [json.loads(line) for line in captured.out.splitlines()]
    assert events[-1]["type"] == "result"
    assert "import diagnostic" in captured.err
    assert "tool diagnostic" in captured.err


def test_cli_eval_concurrent_fresh_agents_and_json_report(tmp_path, capsys):
    path = tmp_path / "agent.py"
    path.write_text(
        "from aetheragents import Agent, MockProvider\n"
        "def build_agent():\n    return Agent('a', MockProvider(['first', 'second']))\n"
    )
    cases = tmp_path / "cases.jsonl"
    cases.write_text('{"prompt":"go","expect_exact":"first"}\n' * 3)
    report = tmp_path / "report.json"
    assert main(["eval", str(cases), "--agent-file", str(path),
                 "--concurrency", "2", "--json", str(report)]) == 0
    data = json.loads(report.read_text())
    assert data["passed"] == data["total"] == 3
    assert "mean_latency_s" in data
    capsys.readouterr()
