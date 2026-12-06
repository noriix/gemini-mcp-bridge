# `pc-bridge-v3` MCP & Container Environment Guide

This document describes the tools, constraints, and CUDA container environment exposed by the `pc-bridge-v3` MCP server. Use it to operate accurately and efficiently without hitting avoidable errors.

## 1. Architecture & Security Boundary

- **Host MCP Gateway (Windows)**: Handles whitelisted file I/O, job tracking, and host `nvidia-smi` telemetry.
- **Execution Environment (Linux CUDA Container)**: `container_run` executes commands inside an isolated, ephemeral `wslc` (Docker-compatible) Linux container with NVIDIA GPU passthrough (`--gpus all`), no network (`--network none`), and dropped Linux capabilities (`--cap-drop ALL`).
- **Native Windows Execution (`host_run`)**: Disabled by default. The tool only exists if the user explicitly started the server with `-EnableHostExec`.

---

## 2. MCP Tools Reference

### File Tools (Host-side, Whitelisted Roots Only)

All file tools are strictly confined to directories registered in `roots.txt` (symlinks and `..` traversal outside a root are blocked).

| Tool | Signature | Behavior & Limits |
|---|---|---|
| `list_roots` | `list_roots() -> dict[str, str]` | Returns `{alias: host_path}` for all allowed roots. **Call this first** to discover valid `root` aliases. The first root is the default root. |
| `list_dir` | `list_dir(path: str = "") -> list[str]` | Sorted directory listing (`/` suffix for subdirectories). `""` lists the default root. |
| `read_text` | `read_text(path: str, start_line: int = 1, end_line: int = 0) -> str` | Reads a UTF-8 file. **Hard limit: 1,000,000 bytes (~1 MB)** checked before reading. `start_line` and `end_line` are 1-based inclusive (`end_line=0` reads to EOF). |
| `write_text` | `write_text(path: str, content: str) -> str` | Atomically writes UTF-8 text (creates parent directories automatically). |

**Path resolution rules for file tools:**
- `""` -> default root
- `"<alias>"` or `"<alias>/sub/file"` -> inside the root mapped to `<alias>`
- Relative path (first segment is not an alias) -> relative to the default root
- Absolute host path -> allowed only if inside a whitelisted root

### Command Execution Tools

| Tool | Signature | Behavior & Limits |
|---|---|---|
| `container_run` | `container_run(command: str, root: str = "", timeout_sec: int = 1800) -> str` | Runs `bash -lc <command>` in a fresh `--rm` `pcbridge-cuda:13.0` container. Mounts **only** the selected `root` (or default root) at `/workspace` (`-w /workspace`). Auto-detaches to a background job after **~50s** (progress reported every 5s). Default timeout: **1800s (30 min)**. Returns status, exit code, and up to the last **8,000 chars** of combined stdout/stderr. |
| `host_run` *(opt-in)* | `host_run(command: str, root: str = "", timeout_sec: int = 1800) -> str` | Runs native Windows `pwsh -NoProfile -NonInteractive -Command <command>` in the selected `root`. **Only available when started with `-EnableHostExec`.** Same 50s auto-detach and 1800s timeout behavior. |

### Job Management & GPU Telemetry

| Tool | Signature | Behavior & Limits |
|---|---|---|
| `job_output` | `job_output(job_id: str, tail_chars: int = 8000) -> str` | Returns job status (`RUNNING`, `DONE`, `TIMEOUT`, `KILLED`, plus `exit=<code>` when finished) and live log tail. `tail_chars` is clamped to `500..50000`. Works while the job is still running. |
| `job_kill` | `job_kill(job_id: str) -> str` | Force-kills a running container (`wslc kill` + process tree kill) or host job. Use immediately on GPU hangs or runaway loops. |
| `job_list` | `job_list() -> list[dict]` | Lists all jobs in the current server session (`job_id`, `kind`, `status`, `exit_code`, `elapsed_sec`). |
| `gpu_status` | `gpu_status() -> str` | Runs host `nvidia-smi` and returns GPU utilization, memory utilization, VRAM used/total, temperature, power draw, and active compute processes. |

---

## 3. Container Environment (`pcbridge-cuda:13.0`)

- **Image**: `pcbridge-cuda:13.0` (~2.48 GB, minimal offline-ready CUDA dev image)
- **Base OS**: Ubuntu 24.04 (`x86_64`)
- **GPU**: Host NVIDIA GPU via `--gpus all` (e.g., RTX 3060 / `sm_86`; check actual model with `gpu_status`)
- **Working Directory**: `/workspace` (bind-mounted from the chosen `root` alias)

### Installed CUDA 13.0 Packages (`/usr/local/cuda-13.0`)
- `cuda-nvcc-13-0` (`nvcc` V13.0.88)
- `cuda-cudart-dev-13-0` (CUDA Runtime headers/libs)
- `libcublas-dev-13-0` (cuBLAS)
- `cuda-nvml-dev-13-0` (NVML)
- `cuda-nvtx-13-0` (NVTX)
- `cuda-cuobjdump-13-0` (`cuobjdump`)
- `cuda-nvdisasm-13-0` (`nvdisasm` — SASS disassembly)

> **Not installed (by design):** cuDNN, cuFFT, cuSPARSE, NPP, Nsight Systems/Compute UI, PyTorch. Do not assume these are present.

### Installed Build & Dev Tools
- `build-essential` (`gcc`, `g++`, `make`)
- `cmake`, `ninja-build`, `ccache`, `pkg-config`
- `git`, `python3`, `python3-pip`, `python3-venv`, `curl`, `ca-certificates`

### Environment Variables
- `CUDA_HOME=/usr/local/cuda-13.0`
- `CUDACXX=/usr/local/cuda-13.0/bin/nvcc`
- `PATH=/usr/local/cuda-13.0/bin:...`
- `LD_LIBRARY_PATH=/usr/local/cuda-13.0/lib64`

---

## 4. Operational Constraints & Best Practices

1. **Containers are ephemeral (`--rm`)**: Every `container_run` starts a clean container. Files written outside `/workspace` (e.g., `/tmp`, `/root/.cache`) vanish when the command exits. Keep build directories, benchmarks, and caches (e.g., `CCACHE_DIR=/workspace/.ccache`) inside `/workspace`.
2. **Offline by default (`--network none`)**: Outbound network access is blocked unless the user launched the bridge with `-AllowContainerNet`. Do not run `apt-get`, `pip install`, or remote `git` commands unless confirmed enabled.
3. **No elevated capabilities (`--cap-drop ALL`)**: Privileged syscalls, system-wide `perf`, and root package installation are unavailable.
4. **One root mounted per `container_run`**: Only the `root` argument you pass is mounted at `/workspace`. Other whitelisted roots are not visible inside that container.
5. **Targeting the GPU**: Check the host GPU via `gpu_status()` and compile CUDA kernels for the matching `-arch=sm_XX` (e.g., `-arch=sm_86`) unless a multi-arch build is explicitly requested. Use `cuobjdump` / `nvdisasm` for PTX/SASS inspection.
6. **Handling long builds & benchmarks**:
   - Commands exceeding 50s return `STILL_RUNNING job_id=<id>`. Poll with `job_output("<id>")` until `DONE` / `TIMEOUT` / `KILLED`.
   - Use `gpu_status()` to check VRAM usage, utilization, or stuck compute processes.
   - If a kernel hangs or loops indefinitely, terminate it with `job_kill("<id>")`.
7. **Large files & verbose logs**:
   - `read_text` rejects files over 1 MB; inspect large files via `container_run` (`head`, `tail`, `sed`, `grep`).
   - `container_run` returns only the last 8,000 characters of output. For verbose builds or profilers, redirect full output to a file inside `/workspace` (e.g., `... 2>&1 | tee /workspace/build.log`) and inspect selectively.
