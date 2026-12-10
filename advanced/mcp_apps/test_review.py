import asyncio
import json

from mcp import Client

from advanced.mcp_apps.server import UI_URI, build_server


def test_apps_contract_and_review_flags(tmp_path):
    output = tmp_path / "outputs" / "CASE_A.json"
    output.parent.mkdir()
    output.write_text(
        json.dumps(
            {
                "assessment": {"primary_issue": "unsupported_claim", "confidence": 0.98},
                "financial_resolution": {"recommended_refund_brl": 0, "refund_lines": []},
                "root_cause_analysis": {"responsible_parties": []},
                "data_conflicts": [],
                "evidence_refs": ["ev_linked", "ev_unlinked"],
            }
        ),
        encoding="utf-8",
    )
    trace = tmp_path / "traces" / "trace.jsonl"
    trace.parent.mkdir()
    trace.write_text(
        "\n".join(
            json.dumps(event)
            for event in [
                {
                    "case_id": "CASE_A",
                    "actor": "order-agent",
                    "event_type": "tool_result_consumed",
                    "evidence_refs": ["ev_linked"],
                },
                {
                    "case_id": "CASE_B",
                    "actor": "foreign",
                    "event_type": "tool_result_consumed",
                    "evidence_refs": ["ev_unlinked"],
                },
            ]
        ),
        encoding="utf-8",
    )
    flags = tmp_path / "review" / "flags.jsonl"
    before = (output.read_bytes(), trace.read_bytes())

    async def scenario():
        async with Client(build_server(tmp_path, flags)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
            resource = (await client.read_resource(UI_URI)).contents[0]
            assert resource.mime_type == "text/html;profile=mcp-app"
            assert "ui/initialize" in resource.text
            assert (await client.call_tool("list_cases")).structured_content == {
                "case_ids": ["CASE_A"]
            }
            review = await client.call_tool("review_case", {"case_id": "CASE_A"})
            assert review.content[0].text
            assert review.structured_content["evidence_refs"] == [
                {"evidence_ref": "ev_linked", "actors": ["order-agent"], "linked": True},
                {"evidence_ref": "ev_unlinked", "actors": [], "linked": False},
            ]
            bad = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert bad.is_error and "Invalid case_id" in bad.content[0].text
            bad = await client.call_tool(
                "flag_case", {"case_id": "CASE_A", "reason_code": "../oops"}
            )
            assert bad.is_error and not flags.exists()
            args = {"case_id": "CASE_A", "reason_code": "SOURCE_CONFLICT"}
            result = await client.call_tool("flag_case", args)
            assert result.structured_content["created"]
            repeat = await client.call_tool("flag_case", args)
            assert not repeat.structured_content["created"]
            assert len((await client.call_tool("list_flagged")).structured_content["flags"]) == 1

    asyncio.run(scenario())
    assert len(flags.read_text(encoding="utf-8").splitlines()) == 1
    assert before == (output.read_bytes(), trace.read_bytes())
