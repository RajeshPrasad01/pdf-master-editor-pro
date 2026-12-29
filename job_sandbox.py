"""
PDF Master Editor Pro — Phase 4 Subprocess Job Sandbox (multiprocessing + RLIMIT_AS).
Isolates CPU/RAM-heavy PDF operations (OCR, Compress, Enhance, Export Word/Excel) inside
a short-lived spawned child process with strict memory & wall-clock limits.
If a hostile PDF bomb or C-library OOM kills the child, the HTTP worker and all other
concurrent users remain 100% unaffected (returns clean SandboxJobError -> HTTP 503/422).
"""

import ctypes
import importlib
import multiprocessing
import os
import queue
import sys
import time
import traceback

try:
    import resource
except ImportError:
    resource = None


JOB_SANDBOX_ENABLED = os.environ.get('PDFEDITOR_JOB_SANDBOX', '1').strip().lower() not in ('0', 'false', 'no', 'off')
DEFAULT_MEM_LIMIT_MB = int(os.environ.get('PDFEDITOR_JOB_MEM_LIMIT_MB', 1200))
DEFAULT_TIMEOUT_SEC = float(os.environ.get('PDFEDITOR_JOB_TIMEOUT_SEC', 240.0))


class SandboxJobError(RuntimeError):
    def __init__(self, message: str, http_status: int = 503, code: str = 'SANDBOX_ERROR'):
        super().__init__(message)
        self.http_status = http_status
        self.code = code


def _get_windows_process_rss_bytes(pid: int) -> int:
    """Queries child process working set size on Windows via psapi.GetProcessMemoryInfo."""
    if os.name != 'nt' or not pid:
        return 0
    try:
        PROCESS_QUERY_INFORMATION = 0x0400
        PROCESS_VM_READ = 0x0010

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ('cb', ctypes.c_ulong),
                ('PageFaultCount', ctypes.c_ulong),
                ('PeakWorkingSetSize', ctypes.c_size_t),
                ('WorkingSetSize', ctypes.c_size_t),
                ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                ('PagefileUsage', ctypes.c_size_t),
                ('PeakPagefileUsage', ctypes.c_size_t),
            ]

        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        h_proc = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, int(pid))
        if not h_proc:
            return 0
        try:
            counters = PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            if psapi.GetProcessMemoryInfo(h_proc, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
        finally:
            kernel32.CloseHandle(h_proc)
    except Exception:
        pass
    return 0


def _sandbox_child_entry(module_name: str, func_name: str, args: tuple, kwargs: dict, mem_limit_mb: int, cpu_timeout_sec: int, result_queue, script_dir: str):
    """Entrypoint inside isolated spawned child process."""
    try:
        if script_dir and script_dir not in sys.path:
            sys.path.insert(0, script_dir)

        # Apply strict OS virtual-memory & CPU rlimits on POSIX (Ubuntu production!)
        if resource is not None and mem_limit_mb and mem_limit_mb > 0:
            limit_bytes = int(mem_limit_mb) * 1024 * 1024
            try:
                soft, hard = resource.getrlimit(resource.RLIMIT_AS)
                if hard == resource.RLIM_INFINITY or limit_bytes <= hard:
                    resource.setrlimit(resource.RLIMIT_AS, (limit_bytes, hard))
            except Exception:
                pass
            try:
                if cpu_timeout_sec and cpu_timeout_sec > 0:
                    csoft, chard = resource.getrlimit(resource.RLIMIT_CPU)
                    cap_cpu = int(cpu_timeout_sec) + 5
                    if chard == resource.RLIM_INFINITY or cap_cpu <= chard:
                        resource.setrlimit(resource.RLIMIT_CPU, (cap_cpu, chard))
            except Exception:
                pass

        mod = importlib.import_module(module_name)
        fn = getattr(mod, func_name)
        val = fn(*args, **kwargs)
        result_queue.put({'ok': True, 'result': val})
    except MemoryError:
        result_queue.put({'ok': False, 'code': 'JOB_OOM', 'http_status': 503, 'error': f'Job exceeded isolated memory cap ({mem_limit_mb} MB) and was terminated safely.'})
    except Exception as exc:
        result_queue.put({
            'ok': False,
            'code': 'JOB_EXCEPTION',
            'http_status': 500,
            'error': f'{type(exc).__name__}: {exc}',
            'traceback': traceback.format_exc()[-1500:],
        })


def _probe_allocate_mb(mb: int) -> dict:
    """Built-in test helper used by automated sandbox verification to confirm OOM isolation."""
    mb = int(mb)
    if mb <= 0:
        return {'allocatedMb': 0, 'pid': os.getpid()}
    buf = bytearray(mb * 1024 * 1024)
    for i in range(0, len(buf), 4096):
        buf[i] = 1
    return {'allocatedMb': mb, 'pid': os.getpid()}


def _probe_sleep_sec(sec: float) -> dict:
    time.sleep(float(sec))
    return {'slept': float(sec), 'pid': os.getpid()}


def run_in_sandbox(module_name: str, func_name: str, args: tuple = (), kwargs: dict = None, mem_limit_mb: int = None, timeout_sec: float = None):
    """
    Executes `module_name.func_name(*args, **kwargs)` inside an isolated spawned subprocess
    with strict OS memory cap (`RLIMIT_AS` on Linux, RSS monitor on Windows) and timeout.
    """
    kwargs = kwargs or {}
    mem_cap = int(mem_limit_mb if mem_limit_mb is not None else DEFAULT_MEM_LIMIT_MB)
    timeout = float(timeout_sec if timeout_sec is not None else DEFAULT_TIMEOUT_SEC)
    script_dir = os.path.dirname(os.path.abspath(__file__))

    if not JOB_SANDBOX_ENABLED:
        mod = importlib.import_module(module_name)
        return getattr(mod, func_name)(*args, **kwargs)

    ctx = multiprocessing.get_context('spawn')
    result_queue = ctx.Queue(maxsize=1)
    proc = ctx.Process(
        target=_sandbox_child_entry,
        args=(module_name, func_name, args, kwargs, mem_cap, int(timeout), result_queue, script_dir),
        daemon=True,
    )
    proc.start()

    deadline = time.monotonic() + timeout
    mem_cap_bytes = mem_cap * 1024 * 1024 if mem_cap > 0 else 0
    killed_reason = None

    try:
        while proc.is_alive():
            if time.monotonic() >= deadline:
                killed_reason = ('JOB_TIMEOUT', 503, f'Heavy PDF job timed out after {int(timeout)}s and was safely aborted.')
                proc.terminate()
                proc.join(timeout=2.0)
                if proc.is_alive():
                    proc.kill()
                break

            # Windows RSS watchdog (POSIX enforces RLIMIT_AS directly in kernel)
            if os.name == 'nt' and mem_cap_bytes > 0 and proc.pid:
                rss = _get_windows_process_rss_bytes(proc.pid)
                if rss > mem_cap_bytes:
                    killed_reason = (
                        'JOB_OOM',
                        503,
                        f'Heavy PDF job exceeded isolated memory cap ({mem_cap} MB; RSS={rss // (1024 * 1024)} MB) and was terminated safely without affecting other users.',
                    )
                    proc.terminate()
                    proc.join(timeout=2.0)
                    if proc.is_alive():
                        proc.kill()
                    break

            try:
                msg = result_queue.get(timeout=0.1)
                proc.join(timeout=2.0)
                if msg.get('ok'):
                    return msg.get('result')
                raise SandboxJobError(
                    msg.get('error', 'Sandboxed PDF job failed'),
                    http_status=int(msg.get('http_status', 500)),
                    code=msg.get('code', 'JOB_EXCEPTION'),
                )
            except queue.Empty:
                continue

        if killed_reason is not None:
            raise SandboxJobError(killed_reason[2], http_status=killed_reason[1], code=killed_reason[0])

        # Process exited cleanly or crashed via OS signal/OOM: drain queue once
        try:
            msg = result_queue.get_nowait()
            if msg.get('ok'):
                return msg.get('result')
            raise SandboxJobError(
                msg.get('error', 'Sandboxed PDF job failed'),
                http_status=int(msg.get('http_status', 500)),
                code=msg.get('code', 'JOB_EXCEPTION'),
            )
        except queue.Empty:
            ec = proc.exitcode
            raise SandboxJobError(
                f'Isolated PDF worker exited unexpectedly (exit code {ec}) — possibly killed by OS memory cap ({mem_cap} MB). Parent server remains healthy.',
                http_status=503,
                code='JOB_CRASHED_OR_OOM',
            )
    finally:
        if proc.is_alive():
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.join(timeout=1.0)
        except Exception:
            pass
        try:
            result_queue.close()
            result_queue.join_thread()
        except Exception:
            pass
