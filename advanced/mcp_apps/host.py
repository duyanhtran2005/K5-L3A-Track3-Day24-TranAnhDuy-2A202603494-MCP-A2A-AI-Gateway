from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, build_server


def create_app(root: Path) -> Starlette:
    server = build_server(root)

    async def index(request: Request) -> HTMLResponse:
        return HTMLResponse(Path(__file__).with_name("host.html").read_text(encoding="utf-8"))

    async def resource(request: Request) -> HTMLResponse:
        async with Client(server) as client:
            contents = await client.read_resource(UI_URI)
        page = contents.contents[0].text
        return HTMLResponse(
            page,
            headers={
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                    "frame-ancestors 'self'; base-uri 'none'"
                ),
            },
        )

    async def tools(request: Request) -> JSONResponse:
        tool = request.path_params["tool"]
        if tool not in {"list_cases", "review_case", "flag_case"}:
            return JSONResponse({"error": "Tool unavailable in this host"}, status_code=404)
        if request.headers.get("origin") != str(request.base_url).rstrip("/"):
            return JSONResponse({"error": "Wrong origin"}, status_code=403)
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "Expected JSON"}, status_code=415)
        try:
            arguments = await request.json()
        except ValueError:
            return JSONResponse({"error": "Invalid JSON"}, status_code=400)
        if not isinstance(arguments, dict):
            return JSONResponse({"error": "Expected an object"}, status_code=400)
        async with Client(server) as client:
            result = await client.call_tool(tool, arguments)
        return JSONResponse(result.model_dump(by_alias=True, exclude_none=True, mode="json"))

    return Starlette(
        routes=[
            Route("/", index),
            Route("/view", resource),
            Route("/tools/{tool}", tools, methods=["POST"]),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Local MCP Apps demo host")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    uvicorn.run(create_app(args.root), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
