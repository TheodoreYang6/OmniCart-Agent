"""
OmniCart Agent 一键启动（后端 + 前端 + 数据库连通检查）
用法: python run.py  或  双击运行
关闭: Ctrl+C 同时停止前后端
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _configure_utf8_stdio() -> None:
    """Avoid Windows/PyCharm consoles failing on Unicode status symbols."""
    if os.name != "nt":
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


_configure_utf8_stdio()

PROJECT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = PROJECT_DIR / "backend"
FRONTEND_DIR = PROJECT_DIR / "web-client"
RUNTIME_DIR = PROJECT_DIR / "tmp" / "runtime"
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
BACKEND_HOST = os.getenv("OMNICART_HOST", "0.0.0.0")
BACKEND_PORT = os.getenv("OMNICART_PORT", "8006")
FRONTEND_PORT = os.getenv("OMNICART_WEB_PORT", "5173")
FRONTEND_HOST = "127.0.0.1"
FRONTEND_URL = f"http://{FRONTEND_HOST}:{FRONTEND_PORT}"

_procs: list[subprocess.Popen] = []

OK = "✅"
FAIL = "❌"
WARN = "⚠️ "


# ============================================================
# 数据库连通检查
# ============================================================

def _parse_host_port(url: str, default_port: int) -> tuple[str, int]:
    """从 URL 中提取 host:port（支持 postgresql+asyncpg:// / redis:// / http://）。"""
    m = re.search(r"@?([\w.\-]+):(\d+)", url or "")
    if m:
        return m.group(1), int(m.group(2))
    return "127.0.0.1", default_port


def check_postgres() -> tuple[bool, str]:
    host, port = _parse_host_port(os.getenv("DATABASE_URL", ""), 5432)
    try:
        with socket.create_connection((host, port), timeout=2):
            return True, f"{host}:{port}"
    except OSError as e:
        return False, f"{host}:{port} ({e.__class__.__name__})"


def check_redis() -> tuple[bool, str]:
    host, port = _parse_host_port(os.getenv("REDIS_URL", ""), 6379)
    try:
        with socket.create_connection((host, port), timeout=2) as s:
            s.sendall(b"PING\r\n")
            resp = s.recv(16)
            if b"PONG" in resp:
                return True, f"{host}:{port}"
            return False, f"{host}:{port} (响应异常: {resp!r})"
    except OSError as e:
        return False, f"{host}:{port} ({e.__class__.__name__})"


def check_qdrant() -> tuple[bool, str]:
    base = (os.getenv("QDRANT_URL") or "http://127.0.0.1:6333").rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/healthz", timeout=2) as r:
            if r.status == 200:
                return True, base
            return False, f"{base} (HTTP {r.status})"
    except Exception as e:
        return False, f"{base} ({e.__class__.__name__})"


def check_databases() -> bool:
    """检查三个数据库连通性并打印状态，返回是否全部可用。"""
    print("┌─ 数据库连通检查 ───────────────────────────────")
    all_ok = True
    for name, checker in [("PostgreSQL", check_postgres),
                          ("Redis     ", check_redis),
                          ("Qdrant    ", check_qdrant)]:
        ok, detail = checker()
        all_ok = all_ok and ok
        print(f"│  {OK if ok else FAIL} {name}  {detail}")
    print("└────────────────────────────────────────────────")
    return all_ok


def wait_backend_health(timeout: float = 30.0) -> dict | None:
    """轮询后端 /api/health，返回健康信息（含 DB 真实连接状态）。"""
    host = "127.0.0.1" if BACKEND_HOST == "0.0.0.0" else BACKEND_HOST
    url = f"http://{host}:{BACKEND_PORT}/api/health"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                return json.loads(r.read().decode())
        except Exception:
            time.sleep(0.5)
    return None


def _port_open(host: str, port: str) -> bool:
    """Check whether a TCP listener exists."""
    try:
        with socket.create_connection((host, int(port)), timeout=0.5):
            return True
    except OSError:
        return False


def wait_frontend_health(timeout: float, frontend: subprocess.Popen | None = None) -> bool:
    """Wait for the Vite client on the configured loopback address."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"{FRONTEND_URL}/@vite/client", method="HEAD")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if frontend is not None and frontend.poll() is not None:
            return False
        try:
            with opener.open(request, timeout=1) as response:
                if response.status == 200 and "javascript" in response.headers.get_content_type():
                    return True
        except OSError:
            pass
        time.sleep(0.25)
    return False


def _windows_listening_pid(port: int) -> int | None:
    """Return the Windows TCP listener PID without relying on Unix lsof."""
    try:
        output = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5,
        ).stdout
    except Exception:
        return None
    needle = f":{port}"
    for line in output.splitlines():
        columns = line.split()
        if len(columns) >= 5 and columns[1].endswith(needle) and columns[3].upper() == "LISTENING":
            try:
                return int(columns[-1])
            except ValueError:
                return None
    return None


def _windows_command_line(pid: int) -> str:
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        return result.stdout.strip()
    except Exception:
        return ""


def clear_drifted_vite_instances() -> None:
    """Keep exactly the configured Vite port for this workspace on Windows.

    Vite silently increments its port by default.  That is harmful here because
    screenshots, proxy cookies and the user-facing browser shortcut then point
    at different live instances.  Only processes whose command line proves
    they are this project's Vite are terminated; unrelated Node processes are
    never touched.
    """
    if os.name != "nt":
        return
    project_marker = str(FRONTEND_DIR).lower().replace("/", "\\")
    removed: list[tuple[int, int]] = []
    for candidate in range(int(FRONTEND_PORT) + 1, int(FRONTEND_PORT) + 10):
        pid = _windows_listening_pid(candidate)
        if not pid:
            continue
        command = _windows_command_line(pid).lower().replace("/", "\\")
        if "vite" not in command or project_marker not in command:
            continue
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, text=True, timeout=8)
            removed.append((candidate, pid))
        except Exception:
            pass
    if removed:
        print(f"{OK} 已清理端口漂移的前端实例: {removed}")


# ============================================================
# 进程管理
# ============================================================

def _spawn(cmd: list[str], cwd: Path, tag: str) -> subprocess.Popen:
    """启动子进程并用 [tag] 前缀转发其输出。"""
    proc = subprocess.Popen(
        cmd, cwd=str(cwd),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    _procs.append(proc)

    log_path = RUNTIME_DIR / ("backend.log" if tag == "后端" else "frontend.log")

    def _read():
        # 同时写文件，避免通过 IDE/双击启动时子进程刚退出却丢失真正异常。
        with log_path.open("a", encoding="utf-8", errors="replace") as log_file:
            log_file.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(cmd)} ---\n")
            log_file.flush()
            for line in iter(proc.stdout.readline, ""):
                if line:
                    log_file.write(line)
                    log_file.flush()
                try:
                    print(f"  [{tag}] {line.rstrip()}")
                except UnicodeEncodeError:
                    pass

    threading.Thread(target=_read, daemon=True).start()
    return proc


def cleanup(signum=None, frame=None):
    alive = [p for p in _procs if p.poll() is None]
    if alive:
        print("\n正在停止前后端服务...")
        for p in alive:
            p.terminate()
        for p in alive:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        print("已全部停止")
    sys.exit(0)


# ============================================================
# 启动前清理残留进程
# ============================================================

def kill_stale_processes():
    """杀掉上次残留的前后端进程（端口占用 + 旧 uvicorn/run.py），防止启动失败。

    多实例混跑会抢占 MPS 显存、导致端口漂移，启动前统一清场。
    """
    me = os.getpid()
    stale: set[int] = set()

    # 1. 占用前后端端口的进程
    for port in (BACKEND_PORT, FRONTEND_PORT):
        try:
            out = subprocess.run(["lsof", "-ti", f":{port}"],
                                 capture_output=True, text=True, timeout=5)
            stale.update(int(p) for p in out.stdout.split() if p.strip())
        except Exception:
            pass

    # 2. 残留的后端 uvicorn / 旧 run.py 守护进程
    for pattern in ("uvicorn app.main:app", "run.py"):
        try:
            out = subprocess.run(["pgrep", "-f", pattern],
                                 capture_output=True, text=True, timeout=5)
            stale.update(int(p) for p in out.stdout.split() if p.strip())
        except Exception:
            pass

    # 排除自己与父进程，防止自杀
    stale.discard(me)
    stale.discard(os.getppid())

    if not stale:
        return
    for pid in stale:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    print(f"已清理 {len(stale)} 个残留进程: {sorted(stale)}")
    time.sleep(1)  # 等端口/MPS 释放


# ============================================================
# 主流程
# ============================================================

def main():
    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    print("╔════════════════════════════════════════════════╗")
    print("║   OmniCart Agent · 一键启动（前端+后端+DB检查）  ║")
    print("╚════════════════════════════════════════════════╝")

    # 0. 先复用已经健康的后端。此前 Windows 下的 lsof/pgrep 不存在，清理
    # 实际无效；二次启动会因 8006 被占用而立即失败并触发 cleanup，造成
    # “启动器一打开就退出”的错觉。只有显式请求时才尝试重启旧进程。
    existing_health = wait_backend_health(timeout=1.2)
    if os.getenv("OMNICART_RESTART", "").lower() in {"1", "true", "yes"}:
        kill_stale_processes()
        existing_health = None
    elif existing_health:
        print(f"{OK} 复用已运行后端：http://127.0.0.1:{BACKEND_PORT}")

    clear_drifted_vite_instances()

    # 1. 数据库连通检查
    if not check_databases():
        print(f"{WARN}存在不可用的数据库 — 后端将自动降级（如 JSON 模式），"
              f"如需完整功能请先启动对应服务。")

    # 2. 启动后端（已有健康实例则不抢占端口）
    backend = None
    if not existing_health:
        backend = _spawn(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", BACKEND_HOST, "--port", BACKEND_PORT, "--log-level", "info"],
            cwd=BACKEND_DIR, tag="后端",
        )

    # 3. 启动前端并固定端口，复用前先验证 Vite 能响应 HTTP。
    frontend = None
    frontend_ready = False
    if (FRONTEND_DIR / "package.json").exists():
        vite = FRONTEND_DIR / "node_modules" / "vite" / "bin" / "vite.js"
        if _port_open(FRONTEND_HOST, FRONTEND_PORT):
            frontend_ready = wait_frontend_health(timeout=2)
            if frontend_ready:
                print(f"{OK} 复用已运行前端：{FRONTEND_URL}")
            else:
                print(f"{WARN}前端端口 {FRONTEND_PORT} 已被占用，但 Vite 未响应。")
        elif vite.is_file():
            frontend = _spawn(
                ["node", str(vite), "--host", FRONTEND_HOST,
                 "--port", FRONTEND_PORT, "--strictPort"],
                cwd=FRONTEND_DIR, tag="前端",
            )
        else:
            print(f"{WARN}web-client 缺少 Vite，跳过前端。"
                  f"请先执行: cd web-client && npm install")

    # 4. 等待后端就绪并显示真实 DB 连接状态（后端视角）
    health = existing_health or wait_backend_health()
    if backend is not None and backend.poll() is not None:
        print(f"\n{FAIL} 后端启动失败，请检查 {RUNTIME_DIR / 'backend.log'}")
        cleanup()
    if frontend is not None:
        frontend_ready = wait_frontend_health(timeout=15, frontend=frontend)
        if not frontend_ready:
            print(f"{FAIL} 前端未就绪，请检查 {RUNTIME_DIR / 'frontend.log'}")
    elif frontend_ready:
        frontend_ready = wait_frontend_health(timeout=2)
        if not frontend_ready:
            print(f"{FAIL} 被复用的前端已停止响应：{FRONTEND_URL}")
    host_show = "127.0.0.1" if BACKEND_HOST == "0.0.0.0" else BACKEND_HOST

    print("┌─ 服务就绪 ─────────────────────────────────────")
    if health:
        print(f"│  {OK} 后端   http://{host_show}:{BACKEND_PORT}  "
              f"(v{health.get('version', '?')})")
        for db in ("postgres", "qdrant", "redis"):
            status = health.get(db, "unknown")
            mark = OK if status == "connected" else FAIL
            print(f"│     {mark} {db}: {status}")
    else:
        print(f"│  {WARN}后端健康检查超时，请留意日志")
    if frontend_ready:
        print(f"│  {OK} 前端   {FRONTEND_URL}")
    print("│")
    print("│  按 Ctrl+C 停止本次启动的服务")
    print("└────────────────────────────────────────────────")

    # 5. 守护后端，前端退出时报告故障并保留后端进程。
    try:
        while True:
            if backend is not None and backend.poll() is not None:
                print(f"\n{FAIL} 后端进程已退出 (code={backend.returncode})，日志：{RUNTIME_DIR / 'backend.log'}")
                break
            if backend is None and not wait_backend_health(timeout=1.0):
                print(f"\n{FAIL} 被复用的后端已停止，请重新启动。")
                break
            if frontend_ready and not _port_open(FRONTEND_HOST, FRONTEND_PORT):
                frontend_ready = False
                print(f"\n{FAIL} 前端已停止监听：{FRONTEND_URL}，请检查前端进程。")
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        cleanup()


if __name__ == "__main__":
    main()
