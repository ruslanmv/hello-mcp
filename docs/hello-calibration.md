# LM-046 · Calibrate the hello stdio fixture

Use this check to distinguish a working MCP exchange, a wrong greeting and a lost response. It targets the [reviewed server revision](https://github.com/ruslanmv/hello-mcp/blob/c80b16a581ae8f4114bbc55850c64e7faef2600f/agents/hello_world/server_stdio.py) over stdio only. It cannot grant a ranking, publish a result or enroll the server for maintenance.

## Reproduce

Use Linux with Python 3.11+, util-linux `unshare`, and permission to create user and network namespaces. Prepare the project dependencies before the offline run. The existing MCP 1.12 line needs Pydantic below 2.14. For a test environment, include the development dependency group.

```sh
make calibrate-stdio
.venv/bin/python -I -B scripts/hello_calibration.py --timeout 10
.venv/bin/python -m pytest -q tests/test_hello_calibration.py
```

The make target uses `.venv/bin/python` by default. Override `CALIBRATION_PYTHON` for another prepared interpreter. The target never runs the installation, registration or background server targets. An unavailable namespace, missing dependency or mismatched source pin cannot trigger an unisolated retry.

The harness hashes the original entry point and runs the checked bytes from a fresh temporary directory. It supplies a minimal environment, closes stdin and waits for EOF. Timeout or cancellation kills and reaps the child. The default budget of ten seconds covers startup, the exchange and normal exit. The maximum is thirty seconds.

| CLI exit | Verdict | Meaning |
| --- | --- | --- |
| 0 | pass | One advertised `hello` with the exact empty object schema, one call with `{}`, one text block equal to `Hello, stdio World!`, then a clean exit. |
| 1 | fail | A complete exchange contradicted the server, tool or greeting contract. A zero exit alone cannot pass. |
| 2 | uncertain | Setup, protocol, process or deadline failure prevented reliable proof. |

The JSON report identifies the client, negotiated protocol, observed server version, installed MCP SDK, pinned source revision, source digest, call count and exit code. Only a pass includes the artifact digest. It uses the same JSON encoding of the greeting as [Matrix OS LM-001](https://github.com/agent-matrix/matrix-os/pull/15). It is calibration input for an independent verifier. It never contains an independent release decision.

## MatrixLab integration check

Use an already prepared [MatrixLab checkout](https://github.com/agent-matrix/matrixlab/tree/ae28e059fcd05de04d5a7a3c6a940c6a72fb5754) alongside this repository. Install FastAPI in the test environment during preparation. The test verifies both upstream Python file hashes before loading the protocol helpers. Without `MATRIXLAB_ROOT` only this optional test skips.

```sh
env -i PATH=/usr/bin:/bin LANG=C.UTF-8 MATRIXLAB_ROOT="$(realpath ../matrixlab)" \
  unshare --user --map-root-user --net -- \
  .venv/bin/python -B -m pytest -q tests
```

This uses MatrixLab's session object and JSON-RPC helpers in process. There is no HTTP call or service token. The second session stops before the server can respond, then loses the child with one request in the pipe. Expect an uncertain result, closed pipes and zero unreaped children. The separate deadline test uses a sleeping double. The hosted verifier and its publication gate remain outside this check.

## Updating the fixture

Recheck the source revision, schema and greeting with the Matrix OS and MatrixLab owners before changing the pin. Never change the oracle merely to accept unexpected output. To roll back, remove this make target and harness, then repeat the original `agents/hello_world/client_stdio.py` check in the prepared isolated environment. The SSE entry point, catalog manifests and original stdio client and server stay unchanged.
