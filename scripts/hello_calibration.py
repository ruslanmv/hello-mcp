"""One bounded stdio check for the pinned hello fixture. No install or discovery."""
import argparse
import asyncio
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import math
import os
from pathlib import Path
import sys
import tempfile

ENTRY = Path(__file__).resolve().parents[1] / "agents/hello_world/server_stdio.py"
REVISION = "c80b16a581ae8f4114bbc55850c64e7faef2600f"
SOURCE_SHA256 = "504ce3489a042e17f1dc1b662b72c88a9dc18a1c7f5d63e170f59658eb355210"
PROTOCOL = "2024-11-05"
SERVER = {"name": "hello-world-stdio", "version": "0.1.0"}
SCHEMA = {"type": "object", "properties": {}, "required": []}
EXPECTED = "Hello, stdio World!"


class Mismatch(Exception):
    """A complete response contradicted the calibration contract."""


class ProtocolError(Exception):
    """There was no reliable response for this request."""


def unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ProtocolError
        obj[key] = value
    return obj


class StdioClient:
    """Small JSON-RPC client for this fixed three-request exchange."""

    info = {"name": "hello-calibration", "version": "1.0.0"}

    def __init__(self, process):
        self.process = process
        self.request_id = 0

    async def send(self, message):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        await self.process.stdin.drain()

    async def initialized(self):
        await self.send({"method": "notifications/initialized", "params": {}})

    async def request(self, method, params):
        self.request_id += 1
        await self.send({"id": self.request_id, "method": method, "params": params})
        line = await self.process.stdout.readline()
        if not line.endswith(b"\n"):
            raise ProtocolError
        response = json.loads(line, object_pairs_hook=unique_fields)
        if (not isinstance(response, dict) or response.get("jsonrpc") != "2.0"
                or type(response.get("id")) is not int or response["id"] != self.request_id
                or "error" in response or not isinstance(response.get("result"), dict)):
            raise ProtocolError
        return response["result"]


async def check(client, report):
    ready = await client.request("initialize", {
        "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": client.info,
    })
    if ready.get("protocolVersion") != PROTOCOL or ready.get("serverInfo") != SERVER:
        raise Mismatch("unexpected_server")
    report.update(server=dict(SERVER), protocol_version=PROTOCOL)
    capabilities = ready.get("capabilities")
    if not isinstance(capabilities, dict) or not isinstance(capabilities.get("tools"), dict):
        raise Mismatch("missing_tool_capability")
    await client.initialized()
    listing = await client.request("tools/list", {})
    tools = listing.get("tools")
    if (listing.get("nextCursor") is not None or not isinstance(tools, list) or len(tools) != 1
            or not isinstance(tools[0], dict) or tools[0].get("name") != "hello"
            or tools[0].get("inputSchema") != SCHEMA):
        raise Mismatch("unexpected_tool_schema")

    report["calls_sent"] = 1
    result = await client.request("tools/call", {"name": "hello", "arguments": {}})
    if (result.get("isError", False) is not False or "structuredContent" in result
            or result.get("content") != [{"type": "text", "text": EXPECTED}]):
        raise Mismatch("unexpected_greeting")


async def _start(directory):
    # No shell, inherited credentials, configurable package, server command or fallback.
    return await asyncio.create_subprocess_exec(
        "unshare", "--user", "--map-root-user", "--net", "--",
        sys.executable, "-I", "-B", "server_stdio.py",
        env={"PATH": os.defpath, "LANG": "C.UTF-8", "HOME": str(directory), "TMPDIR": str(directory)},
        cwd=directory, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=65536,
    )


async def calibrate(*, timeout=10.0, client_factory=StdioClient):
    """Return a redacted calibration record. The clock covers startup through exit."""
    if not math.isfinite(timeout) or not 0 < timeout <= 30:
        raise ValueError("timeout must be positive and at most 30 seconds")
    report = {
        "revision": REVISION, "transport": "stdio", "tool": "hello", "calls_sent": 0,
        "client": dict(client_factory.info), "server": None, "mcp_sdk": None,
        "status": "uncertain", "verdict": "uncertain", "reason": "unavailable",
        "publication_eligible": False, "ranking_eligible": False, "exit_code": None,
    }
    deadline = asyncio.get_running_loop().time() + timeout
    try:
        source = ENTRY.read_bytes()
        report["source_sha256"] = hashlib.sha256(source).hexdigest()
        if report["source_sha256"] != SOURCE_SHA256:
            report["reason"] = "source_mismatch"
            return report
        report["mcp_sdk"] = version("mcp")
        with tempfile.TemporaryDirectory(prefix="lm046-") as tmp:
            directory = Path(tmp)
            (directory / "server_stdio.py").write_bytes(source)
            async with asyncio.timeout_at(deadline):
                proc = await _start(directory)
            try:
                async with asyncio.timeout_at(deadline):
                    mismatch = None
                    try:
                        await check(client_factory(proc), report)
                    except Mismatch as exc:
                        mismatch = str(exc)
                    proc.stdin.close()
                    if await proc.stdout.readline():
                        raise ProtocolError
                    if await proc.wait() != 0:
                        raise ProtocolError
                    if mismatch:
                        report.update(status="failed", verdict="fail", reason=mismatch)
                    else:
                        # Same text digest as Matrix OS. No raw transcript or public claim.
                        digest = hashlib.sha256(json.dumps(EXPECTED).encode()).hexdigest()
                        report.update(status="passed", verdict="pass", reason="exact_greeting",
                                      artifact={"ref": "fixture://hello/response", "digest": "sha256:" + digest})
            finally:
                proc.stdin.close()
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                await proc.communicate()
                report["exit_code"] = proc.returncode
    except TimeoutError:
        report["reason"] = "deadline"
    except (ProtocolError, ValueError, asyncio.IncompleteReadError):
        report["reason"] = "incomplete_exchange"
    except (OSError, PackageNotFoundError):
        report["reason"] = "unavailable"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()
    if not 0 < args.timeout <= 30:
        parser.error("timeout must be positive and at most 30 seconds")
    report = asyncio.run(calibrate(timeout=args.timeout))
    print(json.dumps(report, sort_keys=True))
    return {"pass": 0, "fail": 1, "uncertain": 2}[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
