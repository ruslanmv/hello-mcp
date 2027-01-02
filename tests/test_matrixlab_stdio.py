"""Optional, offline LM-010 protocol check using the pinned MatrixLab checkout."""
import asyncio
import hashlib
import os
from pathlib import Path
import signal
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import hello_calibration as calibration

# agent-matrix/matrixlab at ae28e059fcd05de04d5a7a3c6a940c6a72fb5754
LAB_FILES = {
    "mcp_sandbox.py": "df4caba7fd7198f573221edfc06116f77f624a240401ae6f4a7fc9730e1d67c9",
    "plan.py": "d0d8fe2c66bae9c19ecf4c75cf8dfb7780b8f9505ea801d54099b4bae3e47f65",
}


def test_matrixlab_clean_then_interrupted(tmp_path, monkeypatch):
    checkout = os.getenv("MATRIXLAB_ROOT")
    if not checkout:
        pytest.skip("set MATRIXLAB_ROOT to the pinned MatrixLab checkout for the LM-010 check")
    app = tmp_path / "app"
    app.mkdir()
    (app / "__init__.py").write_bytes(b"")
    for filename, pin in LAB_FILES.items():
        source = (Path(checkout) / "hf/app" / filename).read_bytes()
        assert hashlib.sha256(source).hexdigest() == pin, "MatrixLab source revision mismatch"
        (app / filename).write_bytes(source)
    monkeypatch.syspath_prepend(str(tmp_path))
    with patch.dict(os.environ, {}, clear=True):
        from app import mcp_sandbox as lab
    assert Path(lab.__file__).resolve() == app / "mcp_sandbox.py"
    assert not lab.TOKEN_SHA256

    sessions = []
    calls = []

    class LabClient:
        info = {"name": "matrixhub-hf-sandbox", "version": "0.2.0"}

        def __init__(self, process):
            self.session = lab.Session(id=f"test-{len(sessions)}", entity_id="hello", workdir=tmp_path,
                                       start_command="fixture", install_command=None, process=process)
            sessions.append(self.session)

        async def initialized(self):
            await lab._send_json(self.session.process, {
                "jsonrpc": "2.0", "method": "notifications/initialized", "params": {},
            })

        async def request(self, method, params):
            try:
                reply = await lab._rpc(self.session, method, params)
            except (RuntimeError, lab.HTTPException) as exc:
                raise calibration.ProtocolError from exc
            return reply["result"]

    original = lab._send_json

    async def send(process, message):
        if message["method"] != "tools/call":
            return await original(process, message)
        calls.append(message["params"])
        if len(sessions) == 1:
            return await original(process, message)
        # Freeze the second server before delivering its request. Kill it with
        # the request in its pipe so that a fast response cannot win the race.
        process.send_signal(signal.SIGSTOP)
        while os.waitid(os.P_PID, process.pid, os.WSTOPPED | os.WNOHANG | os.WNOWAIT) is None:
            await asyncio.sleep(0.005)
        await original(process, message)
        process.kill()

    monkeypatch.setattr(lab, "_send_json", send)
    first, second = [asyncio.run(calibration.calibrate(client_factory=LabClient)) for _ in range(2)]
    assert first["verdict"] == "pass" and first["exit_code"] == 0
    assert second["verdict"] == "uncertain" and second["reason"] == "incomplete_exchange"
    assert second["exit_code"] == -signal.SIGKILL and "artifact" not in second
    assert not first["publication_eligible"] and not second["publication_eligible"]
    assert calls == [{"name": "hello", "arguments": {}}] * 2
    assert len(sessions) == 2 and sessions[0].process is not sessions[1].process
    for session in sessions:
        assert session.rpc_id == 3
        assert session.process.stdin.is_closing() and session.process.stdout.at_eof()
        with pytest.raises(ChildProcessError):
            os.waitpid(session.process.pid, os.WNOHANG)
