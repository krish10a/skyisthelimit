from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class McpToolSpec:
    server: str
    remote_name: str
    exposed_name: str  # mcp_<server>_<tool>
    description: str
    input_schema: dict[str, Any]


class _StdioMcpConnection:
    """Lightweight JSON-RPC 2.0 client over stdio (zero external dependencies)."""

    def __init__(self, name: str, command: str, args: list[str], env: dict[str, str] | None = None) -> None:
        self.name = name
        self.command = command
        self.args = args
        self.env = env
        self._proc: asyncio.subprocess.Process | None = None
        self._req_id = 0
        self._lock = asyncio.Lock()

    async def start(self) -> list[McpToolSpec]:
        import os

        proc_env = os.environ.copy()
        if self.env:
            proc_env.update(self.env)

        self._proc = await asyncio.create_subprocess_exec(
            self.command,
            *self.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=proc_env,
        )

        # JSON-RPC 2.0 initialize handshake
        await self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "winskydive", "version": "1.0.0"},
            },
        )
        await self._notify("notifications/initialized", {})

        resp = await self._request("tools/list", {})
        tools: list[McpToolSpec] = []
        for t in resp.get("tools") or []:
            remote_name = str(t.get("name") or "")
            if not remote_name:
                continue
            safe_server = self.name.replace("-", "_")
            safe_tool = remote_name.replace("-", "_")
            tools.append(
                McpToolSpec(
                    server=self.name,
                    remote_name=remote_name,
                    exposed_name=f"mcp_{safe_server}_{safe_tool}",
                    description=str(t.get("description") or f"MCP tool {remote_name} on {self.name}"),
                    input_schema=dict(t.get("inputSchema") or {"type": "object", "properties": {}}),
                )
            )
        return tools

    async def call_tool(self, remote_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await self._request("tools/call", {"name": remote_name, "arguments": arguments})

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        assert self._proc and self._proc.stdin
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        line = (json.dumps(payload) + "\n").encode("utf-8")
        self._proc.stdin.write(line)
        await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any], timeout_s: float = 15.0) -> dict[str, Any]:
        async with self._lock:
            assert self._proc and self._proc.stdin and self._proc.stdout
            self._req_id += 1
            rid = self._req_id
            payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
            self._proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            await self._proc.stdin.drain()

            deadline = asyncio.get_running_loop().time() + timeout_s
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError(f"MCP '{self.name}' timeout on {method}")
                raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=remaining)
                if not raw:
                    raise ConnectionError(f"MCP '{self.name}' stdout closed on {method}")
                try:
                    msg = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if msg.get("id") == rid:
                    if "error" in msg and msg["error"]:
                        raise RuntimeError(f"MCP error ({self.name}.{method}): {msg['error']}")
                    return dict(msg.get("result") or {})

    async def close(self) -> None:
        if self._proc is None:
            return
        try:
            self._proc.terminate()
            await asyncio.wait_for(self._proc.wait(), timeout=2.0)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        self._proc = None


class McpBridge:
    """Optional plug-and-play stdio MCP bridge loaded from repo-root mcp_servers.json."""

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path or (Path(__file__).resolve().parent.parent.parent / "mcp_servers.json")
        self._conns: dict[str, _StdioMcpConnection] = {}
        self.tools: dict[str, McpToolSpec] = {}

    async def load_and_start(self) -> int:
        if not self.config_path.exists():
            return 0
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to parse %s: %s", self.config_path, exc)
            return 0

        servers = raw.get("mcpServers") or {}
        for name, cfg in servers.items():
            cmd = str(cfg.get("command") or "").strip()
            if not cmd:
                continue
            args = [str(a) for a in (cfg.get("args") or [])]
            env = cfg.get("env") if isinstance(cfg.get("env"), dict) else None
            conn = _StdioMcpConnection(name, cmd, args, env)
            try:
                discovered = await conn.start()
                self._conns[name] = conn
                for spec in discovered:
                    self.tools[spec.exposed_name] = spec
                logger.info("MCP server '%s' started (%d tools)", name, len(discovered))
            except Exception as exc:
                logger.warning("MCP server '%s' failed to start: %s", name, exc)
                await conn.close()
        return len(self.tools)

    async def call(self, exposed_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        spec = self.tools.get(exposed_name)
        if spec is None:
            raise ValueError(f"UNKNOWN_MCP_TOOL: {exposed_name}")
        conn = self._conns.get(spec.server)
        if conn is None:
            raise ConnectionError(f"MCP server '{spec.server}' is not running")
        return await conn.call_tool(spec.remote_name, arguments)

    async def close_all(self) -> None:
        for conn in list(self._conns.values()):
            await conn.close()
        self._conns.clear()
        self.tools.clear()
