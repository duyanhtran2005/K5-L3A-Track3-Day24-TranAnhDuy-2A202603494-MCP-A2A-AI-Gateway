from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from mcp import types
from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
UI_FILE = Path(__file__).with_name("review.html")
REASON = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")


def result(data: dict, text: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)], structured_content=data
    )


def build_server(root: Path, flags_path: Path | None = None) -> MCPServer:
    outputs = (root / "outputs").resolve()
    trace = root / "traces" / "trace.jsonl"
    flags = flags_path or root / "advanced" / "mcp_apps" / "review" / "flags.jsonl"
    lock = Lock()

    def case_path(case_id: str) -> Path:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError("Invalid case_id")
        path = outputs / f"{case_id}.json"
        if path.is_symlink() or not path.is_file():
            raise ToolError("No completed output for this case")
        return path

    def flag_rows() -> list[dict[str, str]]:
        if not flags.exists():
            return []
        with flags.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    apps = Apps()
    apps.add_html_resource(UI_URI, UI_FILE.read_text(encoding="utf-8"), name="Case review")

    @apps.tool(resource_uri=UI_URI)
    def review_case(case_id: str) -> types.CallToolResult:
        """Review a completed case, its refund recommendation and trace."""
        output = json.loads(case_path(case_id).read_text(encoding="utf-8"))
        timeline = []
        consumers: dict[str, set[str]] = defaultdict(set)
        with trace.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                event = json.loads(line)
                if event["case_id"] != case_id:
                    continue
                timeline.append(
                    {
                        key: event[key]
                        for key in (
                            "actor",
                            "target",
                            "event_type",
                            "decision_code",
                            "occurred_at",
                            "tool_name",
                        )
                        if key in event
                    }
                )
                if event["event_type"] == "tool_result_consumed":
                    for ref in event.get("evidence_refs", []):
                        consumers[ref].add(event["actor"])
        return result(
            {
                "case_id": case_id,
                "assessment": output["assessment"],
                "financial_resolution": output["financial_resolution"],
                "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
                "data_conflicts": output["data_conflicts"],
                "timeline": timeline,
                "evidence_refs": [
                    {
                        "evidence_ref": ref,
                        "actors": sorted(consumers[ref]),
                        "linked": bool(consumers[ref]),
                    }
                    for ref in output["evidence_refs"]
                ],
            },
            f"{case_id}: {output['assessment']['primary_issue']}",
        )

    @apps.tool(resource_uri=UI_URI, visibility=["app"])
    def flag_case(case_id: str, reason_code: str) -> types.CallToolResult:
        """Record a review flag for an existing case."""
        case_path(case_id)
        if not REASON.fullmatch(reason_code):
            raise ToolError("Invalid reason_code")
        with lock:
            for row in flag_rows():
                if (row["case_id"], row["reason_code"]) == (case_id, reason_code):
                    return result({**row, "created": False}, f"{case_id} already flagged")
            row = {
                "case_id": case_id,
                "reason_code": reason_code,
                "flagged_at": datetime.now(UTC).isoformat(),
            }
            flags.parent.mkdir(parents=True, exist_ok=True)
            with flags.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row) + "\n")
        return result({**row, "created": True}, f"{case_id} flagged for {reason_code}")

    server = MCPServer("case-review", extensions=[apps])

    @server.tool()
    def list_cases() -> types.CallToolResult:
        """List completed case IDs available for review."""
        ids = sorted(
            path.stem
            for path in outputs.glob("*.json")
            if CASE_ID_PATTERN.fullmatch(path.stem) and path.is_file() and not path.is_symlink()
        )
        return result({"case_ids": ids}, f"{len(ids)} completed cases")

    @server.tool()
    def list_flagged() -> types.CallToolResult:
        """List flags recorded by the review app."""
        with lock:
            rows = flag_rows()
        return result({"flags": rows}, f"{len(rows)} review flags")

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="MCP case review server")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    build_server(args.root).run()


if __name__ == "__main__":
    main()
