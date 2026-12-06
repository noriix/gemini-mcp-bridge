# Gemini MCP Bridge v3 (OAuth 2.1 + wslc CUDA container isolation)
# - Host gateway handles OAuth 2.1, encrypted token storage, and whitelisted file access.
# - Commands default to an isolated wslc CUDA container (--gpus all, --network none, --cap-drop ALL).
# - Native Windows execution (host_run) is disabled unless MCP_ENABLE_HOST_EXEC=1 is explicitly set.
import asyncio
import base64
import hashlib
import os
import subprocess
import time
import uuid
from pathlib import Path

from cryptography.fernet import Fernet
from fastmcp import Context, FastMCP
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.dependencies import get_access_token
from key_value.aio.stores.filetree import FileTreeStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from starlette.responses import JSONResponse

BASE = Path(__file__).resolve().parent
STATE = Path(os.environ.get("MCP_STATE_DIR", Path.home() / "AppData/Local/PcBridgeV3"))
JOBS_DIR = STATE / "jobs"
STATE.mkdir(parents=True, exist_ok=True)
JOBS_DIR.mkdir(parents=True, exist_ok=True)

MAX_READ = 1_000_000
SYNC_LIMIT_SEC = 50
DEFAULT_TIMEOUT_SEC = 1800
SECRET_ENV_PREFIXES = ("GOOGLE_", "MCP_")
GEMINI_REDIRECT_URIS = ["https://oauth-redirect.googleusercontent.com/r/*"]


def load_roots() -> dict[str, Path]:
    roots: dict[str, Path] = {}
    f = Path(os.environ.get("MCP_ROOTS_FILE", BASE / "roots.txt"))
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            alias, p = line.split("=", 1)
            roots[alias.strip()] = Path(os.path.expandvars(p.strip())).resolve()
    if not roots:
        roots["share"] = Path(os.environ.get("MCP_SHARE_ROOT", r"C:\MCPShare")).resolve()
    return roots


def _require_env(name: str, min_len: int = 1) -> str:
    val = os.environ.get(name, "").strip()
    if len(val) < min_len:
        raise RuntimeError(f"Environment variable {name} must be set (min length {min_len})")
    return val


def _derive_fernet_key(secret: str) -> bytes:
    digest = hashlib.sha256(f"pc-bridge-v3-storage:{secret}".encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def safe_host_env() -> dict[str, str]:
    """Return host environment stripped of bridge OAuth/JWT secrets."""
    return {
        k: v
        for k, v in os.environ.items()
        if not any(k.upper().startswith(p) for p in SECRET_ENV_PREFIXES)
    }


ROOTS = load_roots()
DEFAULT_ROOT = next(iter(ROOTS.values()))
OWNER_EMAIL = _require_env("MCP_OWNER_EMAIL").lower()
PUBLIC_URL = _require_env("MCP_PUBLIC_URL").rstrip("/")
JWT_KEY = _require_env("MCP_JWT_KEY", min_len=32)
PORT = int(os.environ.get("MCP_PORT", "8765"))
CONTAINER_IMAGE = os.environ.get("MCP_CONTAINER_IMAGE", "pcbridge-cuda:13.0").strip()
CONTAINER_NETWORK = os.environ.get("MCP_CONTAINER_NETWORK", "none").strip() or "none"
ENABLE_HOST_EXEC = os.environ.get("MCP_ENABLE_HOST_EXEC", "0").strip() == "1"

_storage_key = os.environ.get("MCP_STORAGE_KEY", "").strip()
_fernet = Fernet(_storage_key.encode("utf-8") if _storage_key else _derive_fernet_key(JWT_KEY))
_encrypted_store = FernetEncryptionWrapper(
    key_value=FileTreeStore(data_directory=STATE / "oauth-store"),
    fernet=_fernet,
)

provider = GoogleProvider(
    client_id=_require_env("GOOGLE_OAUTH_CLIENT_ID"),
    client_secret=_require_env("GOOGLE_OAUTH_CLIENT_SECRET"),
    base_url=PUBLIC_URL,
    required_scopes=["openid", "https://www.googleapis.com/auth/userinfo.email"],
    allowed_client_redirect_uris=GEMINI_REDIRECT_URIS,
    client_storage=_encrypted_store,
    jwt_signing_key=JWT_KEY,
    enable_cimd=False,
)
mcp = FastMCP("pc-bridge-v3", auth=provider)

jobs: dict[str, dict] = {}


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request):
    return JSONResponse({"ok": True})


def require_owner() -> None:
    tok = get_access_token()
    claims = (tok.claims or {}) if tok else {}
    email = str(claims.get("email") or "").lower()
    if claims.get("email_verified") is False:
        raise PermissionError("owner email not verified")
    if not email or email != OWNER_EMAIL:
        raise PermissionError("owner only")


def resolve(path: str = "") -> Path:
    """Resolve '' | 'alias' | 'alias/sub' | absolute path inside a root | path relative to default root."""
    p = (path or "").replace("\\", "/").strip("/")
    first = p.split("/", 1)[0] if p else ""
    if first in ROOTS:
        q = (ROOTS[first] / p[len(first):].lstrip("/")).resolve()
        if q.is_relative_to(ROOTS[first]):
            return q
        raise ValueError("path escapes whitelisted root")
    raw = Path(path)
    if raw.is_absolute():
        q = raw.resolve()
        if any(q.is_relative_to(r) for r in ROOTS.values()):
            return q
        raise ValueError("absolute path is not inside any whitelisted root")
    q = (DEFAULT_ROOT / p).resolve()
    if not q.is_relative_to(DEFAULT_ROOT):
        raise ValueError("path escapes whitelisted root")
    return q


def root_path_of(root_alias: str | None) -> Path:
    if not root_alias:
        return DEFAULT_ROOT
    if root_alias in ROOTS:
        return ROOTS[root_alias]
    raise ValueError(f"unknown root alias: {root_alias}")


@mcp.tool
def list_roots() -> dict[str, str]:
    require_owner()
    return {a: str(p) for a, p in ROOTS.items()}


@mcp.tool
def list_dir(path: str = "") -> list[str]:
    require_owner()
    d = resolve(path)
    return [x.name + ("/" if x.is_dir() else "") for x in sorted(d.iterdir())]


@mcp.tool
def read_text(path: str, start_line: int = 1, end_line: int = 0) -> str:
    """Read UTF-8 text file (max 1MB). Optional 1-based inclusive line range."""
    require_owner()
    f = resolve(path)
    if not f.is_file():
        raise FileNotFoundError(f"not a file: {path}")
    if f.stat().st_size > MAX_READ:
        raise ValueError(f"file too large (>{MAX_READ} bytes)")
    text = f.read_text(encoding="utf-8")
    if start_line <= 1 and end_line <= 0:
        return text
    lines = text.splitlines(keepends=True)
    s = max(start_line - 1, 0)
    e = end_line if end_line > 0 else len(lines)
    return "".join(lines[s:e])


@mcp.tool
def write_text(path: str, content: str) -> str:
    require_owner()
    f = resolve(path)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".{f.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(f)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return f"wrote {len(content)} chars"


async def _kill_job(j: dict) -> None:
    proc = j["proc"]
    if proc.returncode is not None:
        return
    if j["kind"] == "container" and j.get("container_name"):
        k = await asyncio.create_subprocess_exec(
            "wslc", "kill", j["container_name"],
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await k.wait()
    if proc.returncode is None:
        if os.name == "nt":
            t = await asyncio.create_subprocess_exec(
                "taskkill", "/T", "/F", "/PID", str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await t.wait()
        else:
            proc.kill()
    await proc.wait()


async def _watch_job(jid: str, timeout_sec: int) -> None:
    j = jobs[jid]
    proc = j["proc"]
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout_sec)
        if j["status"] == "RUNNING":
            j["status"] = "DONE"
    except asyncio.TimeoutError:
        j["status"] = "TIMEOUT"
        await _kill_job(j)
    finally:
        j["log_fp"].close()
        j["ended_at"] = time.time()


async def _spawn_job(
    argv: list[str],
    *,
    kind: str,
    cwd: Path | None,
    env: dict[str, str] | None,
    timeout_sec: int,
    container_name: str | None = None,
) -> tuple[str, dict]:
    jid = uuid.uuid4().hex[:8]
    log_path = JOBS_DIR / f"{jid}.log"
    # Direct file redirection avoids pipe buffering and makes live logs immediately readable.
    log_fp = open(log_path, "wb")
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
        )
    except Exception:
        log_fp.close()
        raise
    j = {
        "id": jid,
        "kind": kind,
        "proc": proc,
        "log": log_path,
        "log_fp": log_fp,
        "container_name": container_name,
        "status": "RUNNING",
        "started_at": time.time(),
        "ended_at": None,
    }
    jobs[jid] = j
    j["watcher"] = asyncio.create_task(_watch_job(jid, max(1, timeout_sec)))
    return jid, j


def _read_log_tail(log_path: Path, tail_chars: int = 8000) -> str:
    if not log_path.exists():
        return ""
    size = log_path.stat().st_size
    read_bytes = min(size, max(tail_chars * 4, 32768))
    with open(log_path, "rb") as fp:
        if size > read_bytes:
            fp.seek(size - read_bytes)
        data = fp.read()
    return data.decode("utf-8", errors="replace")[-tail_chars:]


async def _wait_or_detach(jid: str, ctx: Context) -> str:
    j = jobs[jid]
    proc = j["proc"]
    elapsed = 0
    while proc.returncode is None and elapsed < SYNC_LIMIT_SEC:
        await asyncio.sleep(5)
        elapsed += 5
        await ctx.report_progress(elapsed, SYNC_LIMIT_SEC, f"running {elapsed}s (job_id={jid})")
    if proc.returncode is None:
        return f"STILL_RUNNING job_id={jid} -- poll job_output('{jid}') or stop with job_kill('{jid}')"
    await j["watcher"]
    return f"{j['status']} (exit={proc.returncode})\n{_read_log_tail(j['log'])}"


@mcp.tool
async def container_run(
    command: str,
    ctx: Context,
    root: str = "",
    timeout_sec: int = DEFAULT_TIMEOUT_SEC,
) -> str:
    """Run bash command in isolated wslc CUDA container (--gpus all, --network none, --cap-drop ALL).

    The chosen whitelisted root is mounted at /workspace. Auto-detaches to a background job after ~50s.
    """
    require_owner()
    host_dir = root_path_of(root)
    cname = f"pcbridge-{uuid.uuid4().hex[:8]}"
    argv = [
        "wslc", "run", "--rm",
        "--name", cname,
        "--gpus", "all",
        "--network", CONTAINER_NETWORK,
        "--cap-drop", "ALL",
        "-v", f"{host_dir}:/workspace",
        "-w", "/workspace",
        CONTAINER_IMAGE,
        "bash", "-lc", command,
    ]
    jid, _ = await _spawn_job(
        argv,
        kind="container",
        cwd=None,
        env=None,
        timeout_sec=timeout_sec,
        container_name=cname,
    )
    return await _wait_or_detach(jid, ctx)


if ENABLE_HOST_EXEC:
    @mcp.tool
    async def host_run(
        command: str,
        ctx: Context,
        root: str = "",
        timeout_sec: int = DEFAULT_TIMEOUT_SEC,
    ) -> str:
        """Run native Windows pwsh command (only available when started with -EnableHostExec).

        Bridge OAuth/JWT secrets are stripped from child environment variables.
        """
        require_owner()
        cwd = root_path_of(root)
        argv = ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command]
        jid, _ = await _spawn_job(
            argv,
            kind="host",
            cwd=cwd,
            env=safe_host_env(),
            timeout_sec=timeout_sec,
        )
        return await _wait_or_detach(jid, ctx)


@mcp.tool
def job_output(job_id: str, tail_chars: int = 8000) -> str:
    """Read status and latest log tail of a running or finished job."""
    require_owner()
    j = jobs.get(job_id)
    if not j:
        return "unknown job_id"
    rc = j["proc"].returncode
    header = f"{j['status']}" if rc is None else f"{j['status']} (exit={rc})"
    return f"{header}\n{_read_log_tail(j['log'], tail_chars=max(500, min(tail_chars, 50000)))}"


@mcp.tool
async def job_kill(job_id: str) -> str:
    """Force-stop a running container or host job (use on GPU hangs or runaway loops)."""
    require_owner()
    j = jobs.get(job_id)
    if not j:
        return "unknown job_id"
    if j["proc"].returncode is not None:
        return f"already finished ({j['status']}, exit={j['proc'].returncode})"
    j["status"] = "KILLED"
    await _kill_job(j)
    await j["watcher"]
    return f"killed job_id={job_id}"


@mcp.tool
def job_list() -> list[dict]:
    """List jobs started in this server session."""
    require_owner()
    return [
        {
            "job_id": jid,
            "kind": j["kind"],
            "status": j["status"],
            "exit_code": j["proc"].returncode,
            "elapsed_sec": round((j["ended_at"] or time.time()) - j["started_at"], 1),
        }
        for jid, j in jobs.items()
    ]


@mcp.tool
async def gpu_status() -> str:
    """Return NVIDIA GPU utilization, VRAM, temperature, power, and active compute processes."""
    require_owner()
    proc = await asyncio.create_subprocess_exec(
        "nvidia-smi",
        "--query-gpu=index,name,utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu,power.draw",
        "--format=csv",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    p2 = await asyncio.create_subprocess_exec(
        "nvidia-smi",
        "--query-compute-apps=pid,process_name,used_memory",
        "--format=csv",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out2, _ = await p2.communicate()
    return (
        "=== GPU ===\n"
        + out.decode("utf-8", errors="replace").strip()
        + "\n\n=== COMPUTE APPS ===\n"
        + out2.decode("utf-8", errors="replace").strip()
    )


if __name__ == "__main__":
    for r in ROOTS.values():
        r.mkdir(parents=True, exist_ok=True)
    mcp.run(transport="http", host="127.0.0.1", port=PORT, path="/mcp")
