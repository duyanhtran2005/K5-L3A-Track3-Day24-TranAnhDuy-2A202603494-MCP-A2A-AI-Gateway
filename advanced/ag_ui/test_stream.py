import asyncio
import json
import shutil
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
from mcp import Client

from advanced.ag_ui.app import create_app
from evidence_mock.server import EvidenceService, build_server
from evidence_mock.world import WORLD_VERSION, World

ROOT = Path(__file__).resolve().parents[2]
CASE = {
    "case_id": "CASE_A",
    "referenced_order_ids": ["o1"],
    "customer_message": "My order was canceled but I was still charged.",
    "received_at": "",
}
MOCK = {
    "world_version": WORLD_VERSION,
    "orders": {"o1": {"order_id": "o1", "order_status": "canceled"}},
    "items": {},
    "payments": {
        "o1": [{"payment_reference": "test-payment", "status": "captured", "payment_value": 12.5}]
    },
    "shipments": {},
    "refunds": {},
    "sellers": {},
    "customers": {},
    "products": {},
    "policies": {"refund": {"canceled_or_unavailable_after_payment": "Refund full"}},
    "case_scopes": {"CASE_A": {"order_ids": ["o1"]}},
}


@pytest.fixture
def root(tmp_path):
    shutil.copytree(ROOT / "contracts", tmp_path / "contracts")
    return tmp_path


async def request(client, run_id, *, props=None, question=None):
    messages = [{"role": "user", "id": "q1", "content": question}] if question else []
    response = await client.post(
        "/agent",
        json={
            "threadId": "thread1",
            "runId": run_id,
            "messages": messages,
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": props or {},
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]


def test_investigation_order_replay_retry_and_followup(root):
    attempts = []
    service = EvidenceService(World(MOCK), root / "demo-audit.jsonl")

    @asynccontextmanager
    async def source():
        async with Client(build_server(service)) as client:

            class Adapter:
                async def call(self, tool, *, case_id, **args):
                    attempts.append(tool)
                    if len(attempts) == 1:
                        raise RuntimeError("503 service unavailable")
                    response = await client.call_tool(tool, {"case_id": case_id, **args})
                    assert not response.is_error, response
                    return response.structured_content or json.loads(response.content[0].text)

            yield Adapter()

    async def scenario():
        app = create_app(root, cases={"CASE_A": CASE}, source_factory=source)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            events = await request(client, "investigate", props={"caseId": "CASE_A"})
            assert events[0]["type"] == "RUN_STARTED"
            assert events[-1]["type"] == "RUN_FINISHED"
            assert sum(e["type"] in {"RUN_ERROR", "RUN_FINISHED"} for e in events) == 1
            tools, messages = defaultdict(list), defaultdict(list)
            steps = set()
            state = None
            for e in events:
                kind = e["type"]
                if kind.startswith("TOOL_CALL_"):
                    tools[e["toolCallId"]].append(kind)
                if kind == "TOOL_CALL_RESULT":
                    assert set(json.loads(e["content"])) == {"evidence_ref", "domain", "found"}
                if kind.startswith("TEXT_MESSAGE_"):
                    messages[e["messageId"]].append(kind)
                if kind == "STEP_STARTED":
                    assert e["stepName"] not in steps
                    steps.add(e["stepName"])
                if kind == "STEP_FINISHED":
                    steps.remove(e["stepName"])
                if kind == "STATE_SNAPSHOT":
                    state = e["snapshot"]
                if kind == "STATE_DELTA":
                    for p in e["delta"]:
                        if p["op"] == "add":
                            assert p["path"] == "/timeline/-"
                            state["timeline"].append(p["value"])
                        else:
                            assert p["op"] == "replace" and p["path"][1:] in state
                            state[p["path"][1:]] = p["value"]
            assert not steps
            assert len(tools) == 3
            assert all(
                v == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]
                for v in tools.values()
            )
            assert list(messages.values()) == [
                [
                    "TEXT_MESSAGE_START",
                    "TEXT_MESSAGE_CONTENT",
                    "TEXT_MESSAGE_END",
                ]
            ]
            assert sum(e["type"] == "CUSTOM" and e["name"] == "mcp_retry" for e in events) == 1
            assert state["status"] == "done" and state["retries"] == 1
            assert state["output"]["case_id"] == "CASE_A"
            assert {e["event_type"] for e in state["timeline"]} >= {
                "case_received",
                "task_assigned",
                "handoff",
                "verification_completed",
                "case_finalized",
            }
            followup = await request(client, "followup", question="Hoàn bao nhiêu?")
            assert [e["type"] for e in followup] == [
                "RUN_STARTED",
                "TEXT_MESSAGE_START",
                "TEXT_MESSAGE_CONTENT",
                "TEXT_MESSAGE_END",
                "RUN_FINISHED",
            ]
            assert "12.50 BRL" in followup[2]["delta"]
            assert len(attempts) == 4

    asyncio.run(scenario())
    assert (root / "traces" / "agui-trace.jsonl").exists()
    assert not (root / "traces" / "trace.jsonl").exists()


def test_solver_exception_ends_stream_without_private_message(root):
    @asynccontextmanager
    async def source():
        yield object()

    async def failing_solver(*args):
        raise NotImplementedError("private details")

    async def scenario():
        app = create_app(root, cases={"CASE_A": CASE}, source_factory=source, solver=failing_solver)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            events = await request(client, "fail", props={"caseId": "CASE_A"})
            assert events[0]["type"] == "RUN_STARTED"
            assert events[-1]["type"] == "RUN_ERROR"
            assert sum(e["type"] in {"RUN_ERROR", "RUN_FINISHED"} for e in events) == 1
            assert "NotImplementedError" in events[-1]["message"]
            assert "private details" not in str(events)

    asyncio.run(scenario())
