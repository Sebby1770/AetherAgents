"""Run and recover a research workflow, entirely offline.

    python examples/durable_workflow.py

Two research tasks feed a writer. The writer's first attempt fails; resuming
from the checkpoint reuses both completed research results.
"""

from pathlib import Path
from tempfile import TemporaryDirectory

from aetheragents import Agent, MockProvider, ProviderError, WorkflowGraph


def main() -> None:
    attempts = 0

    def write_report(messages):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ProviderError("Simulated temporary outage")
        return "Final report:\n" + messages[-1].content

    researcher = Agent("researcher", MockProvider(["Checkpoints preserve completed work."]))
    reviewer = Agent("reviewer", MockProvider(["Interrupted tools must be safe to retry."]))
    writer = Agent("writer", MockProvider(handler=write_report))
    graph = WorkflowGraph([researcher, reviewer, writer], [
        {"id": "research", "agent": "researcher"},
        {"id": "risks", "agent": "reviewer"},
        {"id": "report", "agent": "writer", "depends_on": ["research", "risks"],
         "prompt": "{input}\n\nFindings: {research}\nRisks: {risks}"},
    ], max_concurrency=2)

    with TemporaryDirectory(prefix="aether-workflow-") as directory:
        checkpoint = Path(directory) / "research.json"
        first = graph.run("Explain reliable agent workflows.", checkpoint=checkpoint)
        print("First attempt:", {key: node.status for key, node in first.nodes.items()})
        assert first.nodes["report"].status == "failed"

        resumed = graph.run("Explain reliable agent workflows.", checkpoint=checkpoint, resume=True)
        assert resumed.ok
        assert len(researcher.provider.calls) == len(reviewer.provider.calls) == 1
        print("\n" + resumed.outputs["report"])
        print("\nResearch calls: 1 each. Writer attempts:", attempts)
        print("\n" + graph.to_mermaid())


if __name__ == "__main__":
    main()
