from __future__ import annotations

import argparse
import asyncio
import json
import logging
import unicodedata
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

import uvicorn
from ag_ui import core
from ag_ui.encoder import EventEncoder
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import GatewayError, ResilientGateway, ToolOutcome, idempotency_key
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

LOGGER = logging.getLogger(__name__)
Emit = Callable[[core.BaseEvent], None]


def patch(op: str, path: str, value: Any) -> core.StateDeltaEvent:
    return core.StateDeltaEvent(delta=[{"op": op, "path": path, "value": value}])


class ObservingGateway:
    def __init__(self, source: Any, emit: Emit) -> None:
        self.emit = emit
        self.gateway = ResilientGateway(source, sleep=self.wait_to_retry)
        self.current: tuple[str, str] | None = None
        self.retries = 0

    async def wait_to_retry(self, delay: float) -> None:
        if self.current is not None:
            call_id, tool = self.current
            self.retries += 1
            self.emit(
                core.CustomEvent(
                    name="mcp_retry",
                    value={
                        "toolCallId": call_id,
                        "tool": tool,
                        "delayMs": round(delay * 1000),
                    },
                )
            )
            self.emit(patch("replace", "/retries", self.retries))
        await asyncio.sleep(delay)

    async def call(self, tool: str, *, case_id: str, **args: str) -> dict[str, Any]:
        call_id = uuid4().hex
        self.current = (call_id, tool)
        self.emit(core.ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool))
        visible_args = {"case_id": case_id, **({"topic": args["topic"]} if "topic" in args else {})}
        self.emit(core.ToolCallArgsEvent(tool_call_id=call_id, delta=json.dumps(visible_args)))
        summary = {"error": "tool_failed"}
        try:
            result = await self.gateway.call(tool, case_id=case_id, **args)
            summary = {
                "evidence_ref": result["evidence_ref"],
                "domain": result["domain"],
                "found": result["data"].get("found", True),
            }
            return result
        finally:
            self.emit(core.ToolCallEndEvent(tool_call_id=call_id))
            self.emit(
                core.ToolCallResultEvent(
                    tool_call_id=call_id,
                    message_id=uuid4().hex,
                    content=json.dumps(summary),
                )
            )
            self.current = None

    async def try_call(self, tool: str, *, case_id: str, **args: str) -> ToolOutcome:
        key = idempotency_key(case_id, tool, args)
        try:
            result = await self.call(tool, case_id=case_id, **args)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), key)
        return ToolOutcome(True, result, None, None, key)


class ObservingTrace:
    def __init__(self, trace: TraceWriter, emit: Emit) -> None:
        self.trace = trace
        self.emit_event = emit
        self.contracts = trace.contracts
        self.steps: dict[str, str] = {}
        self.number = 0

    def close_step(self, actor: str) -> None:
        if (name := self.steps.pop(actor, None)) is not None:
            self.emit_event(core.StepFinishedEvent(step_name=name))

    def emit(self, **fields: Any) -> dict[str, Any]:
        event = self.trace.emit(**fields)
        kind, actor = event["event_type"], event["actor"]
        if kind == "task_assigned" and (target := event.get("target")):
            self.close_step(target)
            self.number += 1
            name = f"{self.number} · {target}"
            self.steps[target] = name
            self.emit_event(core.StepStartedEvent(step_name=name))
        visible = {
            key: event[key]
            for key in (
                "event_type",
                "actor",
                "target",
                "tool_name",
                "decision_code",
                "occurred_at",
            )
            if key in event
        }
        self.emit_event(patch("add", "/timeline/-", visible))
        if kind in {"handoff", "verification_completed"}:
            self.close_step(actor)
        return event

    def close(self) -> None:
        for actor in list(self.steps):
            self.close_step(actor)


def message(emit: Emit, text: str) -> None:
    mid = uuid4().hex
    emit(core.TextMessageStartEvent(message_id=mid, role="assistant"))
    emit(core.TextMessageContentEvent(message_id=mid, delta=text))
    emit(core.TextMessageEndEvent(message_id=mid))


def answer(output: dict, question: str) -> str:
    normalized = unicodedata.normalize("NFD", question.lower().replace("đ", "d"))
    query = "".join(c for c in normalized if not unicodedata.combining(c))
    if any(word in query for word in ("bang chung", "evidence", "ref")):
        refs = output["evidence_refs"]
        return "Evidence: " + (", ".join(refs) if refs else "chưa có ref.")
    if any(word in query for word in ("trach nhiem", "responsib", "ai chiu")):
        parties = output["root_cause_analysis"]["responsible_parties"]
        values = [
            f"{p['party_type']} ({p['party_id']})" if p["party_id"] else p["party_type"]
            for p in parties
        ]
        return "Trách nhiệm: " + (", ".join(values) if values else "chưa xác định.")
    refund = output["financial_resolution"]["recommended_refund_brl"]
    if any(word in query for word in ("hoan", "refund", "bao nhieu")):
        return f"Đề xuất hoàn cho {output['case_id']}: {refund:.2f} BRL."
    assessment = output["assessment"]
    return (
        f"{output['case_id']} · {assessment['primary_issue']} · "
        f"confidence {assessment['confidence']:.2f} · đề xuất hoàn {refund:.2f} BRL."
    )


def create_app(
    root: Path,
    *,
    source_factory: Any = None,
    solver: Callable = solve_case,
    cases: dict[str, dict[str, Any]] | None = None,
) -> Starlette:
    case_map = load_case_set(root).cases if cases is None else cases
    contracts = Contracts(root / "contracts" / "schemas")
    completed: OrderedDict[str, dict] = OrderedDict()
    active: set[str] = set()
    demo_trace = root / "traces" / "agui-trace.jsonl"
    trace = TraceWriter(demo_trace, contracts)

    @asynccontextmanager
    async def default_source():
        settings = Settings.load(root)
        async with connect_gateway(
            settings.mcp_endpoint, settings.team_api_key, contracts
        ) as source:
            yield source

    connect = source_factory or default_source

    async def stream(run: core.RunAgentInput) -> AsyncIterator[str]:
        queue: asyncio.Queue[core.BaseEvent] = asyncio.Queue()
        emit = queue.put_nowait
        encoder = EventEncoder()
        identity = {"thread_id": run.thread_id, "run_id": run.run_id}

        async def work() -> None:
            emit(core.RunStartedEvent(**identity))
            occupied = run.thread_id in active
            observer = None
            if not occupied:
                active.add(run.thread_id)
            try:
                if occupied:
                    emit(core.RunErrorEvent(message="Thread đang xử lý.", code="THREAD_BUSY"))
                    return
                props = run.forwarded_props
                if not isinstance(props, dict):
                    emit(core.RunErrorEvent(message="Thiếu tham số chạy.", code="INVALID_INPUT"))
                    return
                if props.get("caseId") is None:
                    saved = completed.get(run.thread_id)
                    question = next(
                        (
                            m.content
                            for m in reversed(run.messages)
                            if m.role == "user" and isinstance(m.content, str)
                        ),
                        "",
                    )
                    if saved is None or not question.strip():
                        emit(
                            core.RunErrorEvent(
                                message="Chạy điều tra trước khi hỏi.",
                                code="NO_COMPLETED_CASE",
                            )
                        )
                        return
                    message(emit, answer(saved, question))
                else:
                    case_id = props["caseId"]
                    if not isinstance(case_id, str) or case_id not in case_map:
                        emit(core.RunErrorEvent(message="Case không hợp lệ.", code="INVALID_CASE"))
                        return
                    completed.pop(run.thread_id, None)
                    emit(
                        core.StateSnapshotEvent(
                            snapshot={
                                "caseId": case_id,
                                "status": "running",
                                "timeline": [],
                                "output": None,
                                "retries": 0,
                            }
                        )
                    )
                    observer = ObservingTrace(trace, emit)
                    observer.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                    async with connect() as raw:
                        gateway = ObservingGateway(raw, emit)
                        output = await solver(case_map[case_id], gateway, observer)
                        contracts.validate_output(output, "AG-UI output")
                        if output["case_id"] != case_id:
                            raise ValueError("Solver returned another case")
                    observer.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
                    observer.close()
                    completed[run.thread_id] = output
                    if len(completed) > 128:
                        completed.popitem(last=False)
                    emit(patch("replace", "/output", output))
                    emit(patch("replace", "/status", "done"))
                    message(emit, answer(output, ""))
                emit(core.RunFinishedEvent(**identity))
            except Exception as exc:
                if observer is not None:
                    observer.close()
                    emit(patch("replace", "/status", "error"))
                LOGGER.warning("AG-UI run stopped: %s", type(exc).__name__)
                emit(
                    core.RunErrorEvent(
                        message=f"Điều tra dừng do {type(exc).__name__}.",
                        code="INVESTIGATION_FAILED",
                    )
                )
            finally:
                if not occupied:
                    active.discard(run.thread_id)

        task = asyncio.create_task(work())
        try:
            while True:
                event = await queue.get()
                yield encoder.encode(event)
                if isinstance(event, core.RunFinishedEvent | core.RunErrorEvent):
                    return
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def run_agent(request: Request) -> StreamingResponse | JSONResponse:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "Expected JSON"}, status_code=415)
        try:
            run = core.RunAgentInput.model_validate(await request.json())
        except (ValidationError, ValueError):
            return JSONResponse({"error": "Invalid RunAgentInput"}, status_code=400)
        return StreamingResponse(
            stream(run), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    async def index(request: Request) -> HTMLResponse:
        return HTMLResponse(Path(__file__).with_name("index.html").read_text(encoding="utf-8"))

    async def case_ids(request: Request) -> JSONResponse:
        return JSONResponse(list(case_map))

    return Starlette(
        routes=[
            Route("/", index),
            Route("/cases", case_ids),
            Route("/agent", run_agent, methods=["POST"]),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Day 24 AG-UI demo")
    parser.add_argument("--port", type=int, default=8011)
    args = parser.parse_args()
    uvicorn.run(create_app(Path.cwd()), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
