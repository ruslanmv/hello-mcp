"""Acceptance checks run the actual pinned stdio server with no external network."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import hello_calibration as calibration


def test_pinned_server(children):
    report = asyncio.run(calibration.calibrate())
    assert report["revision"] == "c80b16a581ae8f4114bbc55850c64e7faef2600f"
    assert report["status"] == "passed" and report["verdict"] == "pass"
    assert report["transport"] == "stdio"
    assert report["server"] == {"name": "hello-world-stdio", "version": "0.1.0"}
    assert report["client"]["version"] and report["mcp_sdk"]
    assert report["calls_sent"] == 1
    assert report["exit_code"] == 0
    assert not report["publication_eligible"] and not report["ranking_eligible"]
    assert report["artifact"] == {
        "ref": "fixture://hello/response",
        "digest": "sha256:" + hashlib.sha256(json.dumps("Hello, stdio World!").encode()).hexdigest(),
    }


# A private test double. The production CLI cannot choose a different entry point.
DOUBLE = r'''
import json
import os
import sys
import time

assert "SECRET_SENTINEL" not in os.environ
assert os.readlink("/proc/self/ns/net") != PARENT_NETWORK
def read(method):
    obj = json.loads(sys.stdin.readline())
    assert obj["method"] == method
    return obj

def reply(obj, result):
    print(json.dumps({"jsonrpc": "2.0", "id": obj["id"], "result": result}), flush=True)

init = read("initialize")
reply(init, {"protocolVersion": init["params"]["protocolVersion"], "capabilities": {"tools": {}},
             "serverInfo": {"name": "hello-world-stdio", "version": "0.1.0"}})
read("notifications/initialized")
listing = read("tools/list")
tool = {"name": "hello", "inputSchema": {"type": "object", "properties": {}, "required": []}}
reply(listing, LISTING)
if EXPECT_CALL:
    request = read("tools/call")
    assert request["params"] == {"name": "hello", "arguments": {}}
    OUTCOME
assert sys.stdin.read() == ""
'''


def use_double(monkeypatch, tmp_path, *, outcome="pass", listing=None):
    text = (DOUBLE.replace("PARENT_NETWORK", repr(os.readlink("/proc/self/ns/net")))
            .replace("LISTING", listing or '{"tools": [tool]}')
            .replace("EXPECT_CALL", str(listing is None)).replace("OUTCOME", outcome))
    path = tmp_path / "response_double.py"
    path.write_text(text)
    monkeypatch.setattr(calibration, "ENTRY", path)
    monkeypatch.setattr(calibration, "SOURCE_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setenv("SECRET_SENTINEL", "never-forward")


@pytest.fixture
def children(monkeypatch):
    spawned = []
    real = calibration._start

    async def record(directory):
        child = await real(directory)
        spawned.append((child, directory))
        return child

    monkeypatch.setattr(calibration, "_start", record)
    yield spawned
    for proc, directory in spawned:
        assert proc.returncode is not None
        assert proc.stdin.is_closing() and proc.stdout.at_eof()
        assert not directory.exists()
        with pytest.raises(ChildProcessError):
            os.waitpid(proc.pid, os.WNOHANG)


@pytest.mark.parametrize("response", [
    {"content": [{"type": "text", "text": "Hello, stdio World! "}]},
    {"content": [{"type": "text", "text": "Hello, SSE World!"}]},
    {"content": []},
    {"content": [{"type": "text", "text": "Hello, stdio World!"}] * 2},
    {"content": [{"type": "image", "text": "Hello, stdio World!"}]},
    {"content": [{"type": "text", "text": "Hello, stdio World!"}], "isError": True},
    {"content": [{"type": "text", "text": "Hello, stdio World!"}], "structuredContent": {}},
])
def test_zero_exit_is_not_a_pass(monkeypatch, tmp_path, children, response):
    use_double(monkeypatch, tmp_path, outcome=f"reply(request, {response!r})")
    result = asyncio.run(calibration.calibrate())
    assert result["exit_code"] == 0 and result["calls_sent"] == 1
    assert result["status"] == "failed" and result["reason"] == "unexpected_greeting"
    assert result["verdict"] == "fail" and "artifact" not in result
    assert not result["publication_eligible"] and "never-forward" not in json.dumps(result)


@pytest.mark.parametrize("listing", [
    '{"tools": []}', '{"tools": [tool, tool]}', '{"tools": [tool], "nextCursor": "more"}',
    '{"tools": [dict(tool, name="other")]}',
    '{"tools": [dict(tool, inputSchema={"type":"object","properties":{"name":{}}})]}',
])
def test_reject_schema_drift_before_call(monkeypatch, tmp_path, children, listing):
    use_double(monkeypatch, tmp_path, listing=listing)
    result = asyncio.run(calibration.calibrate())
    assert result["reason"] == "unexpected_tool_schema" and result["calls_sent"] == 0
    assert result["exit_code"] == 0 and not result["ranking_eligible"]


@pytest.mark.parametrize("outcome", [
    "sys.exit(0)", "sys.exit(9)", "print('not JSON', flush=True)",
    'reply({"id": 7}, {"content": []})',
    'print(\'{"jsonrpc":"2.0","id":3,"result":{},"result":{}}\', flush=True)',
])
def test_missing_or_unrelated_reply(monkeypatch, tmp_path, children, outcome):
    use_double(monkeypatch, tmp_path, outcome=outcome)
    result = asyncio.run(calibration.calibrate())
    assert result["status"] == result["verdict"] == "uncertain"
    assert "artifact" not in result and len(children) == 1


def test_timeout_kills_and_reaps(monkeypatch, tmp_path, children):
    use_double(monkeypatch, tmp_path, outcome="time.sleep(60)")
    start = time.monotonic()
    report = asyncio.run(calibration.calibrate(timeout=1))
    assert time.monotonic() - start < 4
    assert report["reason"] == "deadline" and report["verdict"] == "uncertain"
    assert report["calls_sent"] == 1 and report["exit_code"] < 0


def test_cancellation_reaps_process(monkeypatch, tmp_path, children):
    use_double(monkeypatch, tmp_path, outcome="time.sleep(60)")

    async def cancel():
        ready = asyncio.Event()

        class Observed(calibration.StdioClient):
            async def send(self, message):
                await super().send(message)
                if message["method"] == "tools/call":
                    ready.set()

        task = asyncio.create_task(calibration.calibrate(client_factory=Observed))
        await asyncio.wait_for(ready.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert len(children) == 1


def test_changed_source_never_runs(monkeypatch, children):
    monkeypatch.setattr(calibration, "SOURCE_SHA256", "0" * 64)
    result = asyncio.run(calibration.calibrate())
    assert result["reason"] == "source_mismatch" and result["verdict"] == "uncertain"
    assert not children


def test_no_isolation_no_fallback(monkeypatch):
    async def unavailable(*args, **kwargs):
        assert args[:4] == ("unshare", "--user", "--map-root-user", "--net")
        assert set(kwargs["env"]) == {"PATH", "LANG", "HOME", "TMPDIR"}
        raise PermissionError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", unavailable)
    result = asyncio.run(calibration.calibrate())
    assert result["verdict"] == "uncertain" and result["calls_sent"] == 0


@pytest.mark.parametrize("timeout", [0, -1, 31, float("nan"), float("inf")])
def test_finite_budget(timeout, children):
    with pytest.raises(ValueError):
        asyncio.run(calibration.calibrate(timeout=timeout))
    assert not children


def test_good_response_with_bad_exit_is_uncertain(monkeypatch, tmp_path, children):
    outcome = 'reply(request, {"content":[{"type":"text","text":"Hello, stdio World!"}]})\nsys.exit(9)'
    use_double(monkeypatch, tmp_path, outcome=outcome)
    result = asyncio.run(calibration.calibrate())
    assert result["exit_code"] == 9
    assert result["status"] == "uncertain" and "artifact" not in result


def test_cli_exit_codes(monkeypatch, capsys):
    for verdict, code in (("pass", 0), ("fail", 1), ("uncertain", 2)):
        async def sample(timeout):
            assert timeout == 5
            return {"verdict": verdict}

        monkeypatch.setattr(calibration, "calibrate", sample)
        monkeypatch.setattr(sys, "argv", ["hello_calibration.py", "--timeout", "5"])
        assert calibration.main() == code
        assert json.loads(capsys.readouterr().out) == {"verdict": verdict}
