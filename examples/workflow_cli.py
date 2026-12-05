"""A workflow factory for CLI runs, dry runs, live events and checkpoint resume.

    aetheragents workflow "Plan a release" --workflow-file examples/workflow_cli.py --events
    aetheragents workflow --workflow-file examples/workflow_cli.py --dry-run
"""

from aetheragents import Agent, MockProvider, WorkflowGraph


def build_workflow() -> WorkflowGraph:
    researcher = Agent("researcher", MockProvider(["Validate the core package and supported Python versions."]))
    reviewer = Agent("reviewer", MockProvider(["Check interrupted runs and document retry semantics."]))
    writer = Agent("writer", MockProvider(handler=lambda messages: messages[-1].content))
    return WorkflowGraph([researcher, reviewer, writer], [
        {"id": "research", "agent": "researcher"},
        {"id": "review", "agent": "reviewer"},
        {"id": "plan", "agent": "writer", "depends_on": ["research", "review"],
         "prompt": "Task: {input}\n\nPlan: {research}\nReview: {review}"},
    ], max_concurrency=2)


if __name__ == "__main__":
    print(build_workflow().run("Plan a release").outputs["plan"])
