"""MCP client communicating with the local Support Ticket MCP server."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Protocol

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.core.exceptions import ServiceUnavailableError

logger = logging.getLogger(__name__)


class TicketMCPClientProtocol(Protocol):
    """Protocol for MCP tool invocation (enables outage & unit tests)."""

    async def list_tools(self) -> list[str]: ...

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]: ...


class StdioTicketMCPClient:
    """Invokes Support Ticket MCP tools over stdio transport with timeouts."""

    def __init__(
        self,
        *,
        database_url: str | None = None,
        timeout_seconds: float = 10.0,
        server_module: str = "app.mcp_server.server",
    ) -> None:
        self._database_url = database_url
        self._timeout_seconds = timeout_seconds
        self._server_module = server_module
        self._backend_dir = Path(__file__).resolve().parents[2]

    def _server_params(self) -> StdioServerParameters:
        env = dict(os.environ)
        if self._database_url:
            env["DATABASE_URL"] = self._database_url
        return StdioServerParameters(
            command=sys.executable,
            args=["-m", self._server_module],
            cwd=str(self._backend_dir),
            env=env,
        )

    async def list_tools(self) -> list[str]:
        """Discover available tool names from the MCP server."""

        async def _discover() -> list[str]:
            async with (
                stdio_client(self._server_params()) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                result = await session.list_tools()
                return [str(tool.name) for tool in result.tools]

        try:
            return await asyncio.wait_for(_discover(), timeout=self._timeout_seconds)
        except Exception as exc:
            logger.warning("MCP list_tools failed: %s", exc)
            raise ServiceUnavailableError(
                detail="Ticket tool server (MCP) is currently unavailable."
            ) from exc

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute one MCP tool call and return its structured JSON payload."""

        async def _invoke() -> dict[str, Any]:
            async with (
                stdio_client(self._server_params()) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                result = await session.call_tool(name, arguments)
                if getattr(result, "isError", False):
                    raise ServiceUnavailableError(
                        detail=f"Ticket tool '{name}' returned a server error."
                    )
                structured = getattr(result, "structured_content", None)
                if isinstance(structured, dict):
                    return structured
                for block in result.content:
                    text = getattr(block, "text", None)
                    if isinstance(text, str):
                        parsed: Any = json.loads(text)
                        if isinstance(parsed, dict):
                            return parsed
                        return {"ok": True, "data": parsed}
                return {"ok": False, "code": "EMPTY_RESULT", "error": "No output"}

        try:
            return await asyncio.wait_for(_invoke(), timeout=self._timeout_seconds)
        except ServiceUnavailableError:
            raise
        except TimeoutError as exc:
            logger.warning("MCP tool '%s' timed out", name)
            raise ServiceUnavailableError(
                detail=(
                    f"Ticket tool '{name}' timed out. Do not assume the "
                    "operation succeeded; please check ticket status first."
                )
            ) from exc
        except Exception as exc:
            logger.warning("MCP tool '%s' failed: %s", name, exc)
            raise ServiceUnavailableError(
                detail="Ticket tool server (MCP) is currently unavailable."
            ) from exc
