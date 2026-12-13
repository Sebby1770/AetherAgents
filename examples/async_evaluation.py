"""Evaluate independent cases concurrently, without API keys or network calls."""

import asyncio
import json

from aetheragents import Agent, MockProvider, arun_cases


def build_agent() -> Agent:
    return Agent("uppercase", MockProvider(handler=lambda messages: messages[-1].content.upper()))


async def main() -> None:
    report = await arun_cases(build_agent, [
        {"name": "greeting", "prompt": "hello", "expect_exact": "HELLO"},
        {"name": "unicode", "prompt": "café", "expect_exact": "CAFÉ"},
        {"name": "token-limit", "prompt": "small", "expect_exact": "SMALL", "max_tokens": 10},
    ], max_concurrency=2, timeout_s=5)
    assert report.ok
    print(json.dumps({
        "passed": report.passed,
        "total": report.total,
        "total_tokens": report.total_tokens,
        "mean_latency_s": report.mean_latency_s,
        "p95_latency_s": report.p95_latency_s,
        "cost_usd": report.cost_usd,
    }, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
