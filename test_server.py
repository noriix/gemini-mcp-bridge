"""Self-checks for Gemini MCP Bridge v3 security boundaries and job control."""
import asyncio
import importlib
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


def _load_server(tmp: Path, enable_host_exec: str = "0"):
    root_a = tmp / "root_a"
    root_b = tmp / "root_b"
    root_a.mkdir(exist_ok=True)
    root_b.mkdir(exist_ok=True)
    roots_file = tmp / "roots.txt"
    roots_file.write_text(f"a = {root_a}\nb = {root_b}\n", encoding="utf-8")

    os.environ["MCP_STATE_DIR"] = str(tmp / "state")
    os.environ["MCP_ROOTS_FILE"] = str(roots_file)
    os.environ["MCP_OWNER_EMAIL"] = "owner@example.com"
    os.environ["MCP_PUBLIC_URL"] = "https://box.tail.ts.net"
    os.environ["MCP_JWT_KEY"] = "0" * 64
    os.environ["GOOGLE_OAUTH_CLIENT_ID"] = "dummy-id.apps.googleusercontent.com"
    os.environ["GOOGLE_OAUTH_CLIENT_SECRET"] = "GOCSPX-dummy-secret"
    os.environ["MCP_ENABLE_HOST_EXEC"] = enable_host_exec

    sys.modules.pop("server", None)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import server
    return importlib.reload(server), root_a, root_b


async def run_tests():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        srv, root_a, root_b = _load_server(tmp, enable_host_exec="0")

        # 1. Redirect URI restriction & encrypted storage
        assert srv.provider._allowed_client_redirect_uris == srv.GEMINI_REDIRECT_URIS
        assert type(srv._encrypted_store).__name__ == "FernetEncryptionWrapper"

        # 2. /healthz must not leak roots
        resp = await srv.healthz(None)
        assert resp.body == b'{"ok":true}', f"unexpected healthz: {resp.body}"

        # 3. host_run must NOT exist by default
        tools = await srv.mcp.list_tools()
        tool_names = {t.name for t in tools}
        assert "container_run" in tool_names
        assert "gpu_status" in tool_names
        assert "job_kill" in tool_names
        assert "host_run" not in tool_names, "host_run should be disabled by default"

        # 4. Path whitelist & traversal blocking
        assert srv.resolve("a/hello.txt") == (root_a / "hello.txt").resolve()
        assert srv.resolve(str(root_b / "x.cu")) == (root_b / "x.cu").resolve()
        for bad in ["a/../../outside.txt", "../outside.txt", r"C:\Windows\System32\drivers\etc\hosts"]:
            try:
                srv.resolve(bad)
                raise AssertionError(f"should have blocked: {bad}")
            except ValueError:
                pass

        # 5. Owner check
        srv.get_access_token = lambda: None
        try:
            srv.require_owner()
            raise AssertionError("unauthenticated must fail")
        except PermissionError:
            pass

        srv.get_access_token = lambda: SimpleNamespace(claims={"email": "other@example.com", "email_verified": True})
        try:
            srv.require_owner()
            raise AssertionError("wrong email must fail")
        except PermissionError:
            pass

        srv.get_access_token = lambda: SimpleNamespace(claims={"email": "owner@example.com", "email_verified": False})
        try:
            srv.require_owner()
            raise AssertionError("unverified email must fail")
        except PermissionError:
            pass

        srv.get_access_token = lambda: SimpleNamespace(claims={"email": "OWNER@example.com", "email_verified": True})
        srv.require_owner()

        # 6. read_text size pre-check & line slicing
        sample = root_a / "sample.txt"
        sample.write_text("L1\nL2\nL3\nL4\n", encoding="utf-8")
        assert srv.read_text("a/sample.txt", start_line=2, end_line=3) == "L2\nL3\n"

        big = root_a / "big.txt"
        big.write_bytes(b"x" * (srv.MAX_READ + 1))
        try:
            srv.read_text("a/big.txt")
            raise AssertionError("oversized file must fail")
        except ValueError:
            pass

        # 7. safe_host_env strips secrets
        env = srv.safe_host_env()
        assert "GOOGLE_OAUTH_CLIENT_SECRET" not in env
        assert "MCP_JWT_KEY" not in env
        assert "MCP_OWNER_EMAIL" not in env

        # 8. Job streaming + job_kill
        jid, _ = await srv._spawn_job(
            [sys.executable, "-c", "import time, sys; print('LIVE_LINE', flush=True); time.sleep(30)"],
            kind="host",
            cwd=root_a,
            env=srv.safe_host_env(),
            timeout_sec=60,
        )
        await asyncio.sleep(0.5)
        out = srv.job_output(jid)
        assert "RUNNING" in out and "LIVE_LINE" in out, f"live log not visible: {out}"
        kill_res = await srv.job_kill(jid)
        assert f"killed job_id={jid}" in kill_res
        assert "KILLED" in srv.job_output(jid)

        # 9. Opt-in host_run registration
        srv2, _, _ = _load_server(tmp, enable_host_exec="1")
        tool_names2 = {t.name for t in await srv2.mcp.list_tools()}
        assert "host_run" in tool_names2, "host_run should be registered when MCP_ENABLE_HOST_EXEC=1"

    print("ALL V3 SELF-CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(run_tests())
