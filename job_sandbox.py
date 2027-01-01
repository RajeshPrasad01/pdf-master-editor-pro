"""
PDF Master Editor Pro — Phase 4 Subprocess Job Sandbox (multiprocessing + RLIMIT_AS).
Isolates CPU/RAM-heavy PDF operations (OCR, Compress, Enhance, Export Word/Excel) inside
a short-lived spawned child process with strict memory & wall-clock limits.
Uses private temp-file JSON + raw-binary sidecar IPC (zero pickle, zero Windows pipe deadlocks)
so large PDF/DOCX/XLSX payloads transfer safely without exhausting pipe buffers or RAM.
"""

import ctypes
import importlib
import json
import multiprocessing
import os
import shutil
import sys
import tempfile
import time
import traceback

try:
    import resource
except ImportError:
    resource = None


JOB_SANDBOX_ENABLED = os.environ.get('PDFEDITOR_JOB_SANDBOX', '1').strip().lower() not in ('0', 'false', 'no', 'off')
DEFAULT_MEM_LIMIT_MB = int(os.environ.get('PDFEDITOR_JOB_MEM_LIMIT_MB', 1200))
DEFAULT_TIMEOUT_SEC = float(os.environ.get('PDFEDITOR_JOB_TIMEOUT_SEC', 240.0))

_WIN_EXIT_LABELS = {
    3221225477: 'Windows native C-extension access violation (0xC0000005)',
    -1073741819: 'Windows native C-extension access violation (0xC0000005)',
    3221225725: 'Windows native stack overflow (0xC00000FD)',
    -1073741571: 'Windows native stack overflow (0xC00000FD)',
    3221226505: 'Windows heap/buffer overrun termination (0xC0000409)',
    -1073740791: 'Windows heap/buffer overrun termination (0xC0000409)',
}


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


def _encode_ipc_value(val, tmp_dir: str, counter: list, prefix: str):
    """Converts Python values into pure JSON + raw binary sidecar files (zero pickle)."""
    if isinstance(val, (bytes, bytearray)):
        idx = counter[0]
        counter[0] += 1
        fname = f'{prefix}_{idx}.bin'
        with open(os.path.join(tmp_dir, fname), 'wb') as fp:
            fp.write(val)
        return {'__sbx_bin__': fname}
    if isinstance(val, tuple):
        return {'__sbx_tuple__': [_encode_ipc_value(v, tmp_dir, counter, prefix) for v in val]}
    if isinstance(val, list):
        return [_encode_ipc_value(v, tmp_dir, counter, prefix) for v in val]
    if isinstance(val, dict):
        return {str(k): _encode_ipc_value(v, tmp_dir, counter, prefix) for k, v in val.items()}
    return val


def _decode_ipc_value(val, tmp_dir: str):
    """Restores JSON + sidecar binary files safely inside the private temp directory."""
    if isinstance(val, dict):
        if len(val) == 1 and '__sbx_bin__' in val:
            fname = os.path.basename(str(val['__sbx_bin__']))
            with open(os.path.join(tmp_dir, fname), 'rb') as fp:
                return fp.read()
        if len(val) == 1 and '__sbx_tuple__' in val:
            return tuple(_decode_ipc_value(v, tmp_dir) for v in val['__sbx_tuple__'])
        return {k: _decode_ipc_value(v, tmp_dir) for k, v in val.items()}
    if isinstance(val, list):
        return [_decode_ipc_value(v, tmp_dir) for v in val]
    return val


def _write_ipc_envelope(tmp_dir: str, filename: str, payload: dict, bin_prefix: str):
    encoded = _encode_ipc_value(payload, tmp_dir, [0], bin_prefix)
    out_path = os.path.join(tmp_dir, filename)
    with open(out_path, 'w', encoding='utf-8') as fp:
        json.dump(encoded, fp)


def _read_ipc_envelope(tmp_dir: str, filename: str) -> dict:
    in_path = os.path.join(tmp_dir, filename)
    with open(in_path, 'r', encoding='utf-8') as fp:
        raw = json.load(fp)
    return _decode_ipc_value(raw, tmp_dir)


def _apply_posix_limits(mem_limit_mb: int, cpu_timeout_sec: int):
    if resource is None:
        return
    if mem_limit_mb and mem_limit_mb > 0:
        limit_bytes = int(mem_limit_mb) * 1024 * 1024
        try:
            _, hard = resource.getrlimit(resource.RLIMIT_AS)
            if hard == resource.RLIM_INFINITY or limit_bytes <= hard:
                resource.setrlimit(resource.RLIMIT_AS, (limit_bytes, hard))
        except Exception:
            pass
    if cpu_timeout_sec and cpu_timeout_sec > 0:
        try:
            _, chard = resource.getrlimit(resource.RLIMIT_CPU)
            cap_cpu = int(cpu_timeout_sec) + 5
            if chard == resource.RLIM_INFINITY or cap_cpu <= chard:
                resource.setrlimit(resource.RLIMIT_CPU, (cap_cpu, chard))
        except Exception:
            pass


def _sandbox_child_entry(module_name: str, func_name: str, tmp_dir: str, mem_limit_mb: int, cpu_timeout_sec: int, script_dir: str):
    """Entrypoint inside isolated spawned child process using private temp-file IPC."""
    stderr_log = os.path.join(tmp_dir, 'stderr.log')
    try:
        err_fp = open(stderr_log, 'w', encoding='utf-8', errors='replace')
        sys.stderr = err_fp
    except Exception:
        err_fp = None
    try:
        if script_dir and script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        _apply_posix_limits(mem_limit_mb, cpu_timeout_sec)

        req = _read_ipc_envelope(tmp_dir, 'in.json')
        args = tuple(req.get('args') or ())
        kwargs = dict(req.get('kwargs') or {})

        mod = importlib.import_module(module_name)
        fn = getattr(mod, func_name)
        val = fn(*args, **kwargs)
        _write_ipc_envelope(tmp_dir, 'out.json', {'ok': True, 'result': val}, 'ret')
    except MemoryError:
        _write_ipc_envelope(tmp_dir, 'out.json', {
            'ok': False,
            'code': 'JOB_OOM',
            'http_status': 503,
            'error': f'Job exceeded isolated memory cap ({mem_limit_mb} MB) and was terminated safely.',
        }, 'err')
    except Exception as exc:
        _write_ipc_envelope(tmp_dir, 'out.json', {
            'ok': False,
            'code': 'JOB_EXCEPTION',
            'http_status': 500,
            'error': f'{type(exc).__name__}: {exc}',
            'traceback': traceback.format_exc()[-1500:],
        }, 'err')
    finally:
        if err_fp is not None:
            try:
                err_fp.flush()
                err_fp.close()
            except Exception:
                pass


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


def _terminate_child(proc):
    try:
        proc.terminate()
        proc.join(timeout=2.0)
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=1.0)
    except Exception:
        pass


def _read_stderr_tail(tmp_dir: str, max_chars: int = 400) -> str:
    stderr_log = os.path.join(tmp_dir, 'stderr.log')
    if not os.path.isfile(stderr_log):
        return ''
    try:
        with open(stderr_log, 'r', encoding='utf-8', errors='replace') as fp:
            raw = fp.read().strip()
        if not raw:
            return ''
        return ' '.join(raw[-max_chars:].split())
    except Exception:
        return ''


def _format_crash_message(exit_code, mem_cap: int, stderr_tail: str) -> tuple:
    win_label = _WIN_EXIT_LABELS.get(exit_code)
    if win_label:
        msg = f'Isolated PDF worker crashed ({win_label}). Parent server remains healthy.'
        code = 'JOB_NATIVE_CRASH'
    elif exit_code in (-9, 137):
        msg = f'Isolated PDF worker was terminated by OS memory limit ({mem_cap} MB, signal SIGKILL). Parent server remains healthy.'
        code = 'JOB_OOM'
    else:
        msg = f'Isolated PDF worker exited unexpectedly (exit code {exit_code}; memory cap {mem_cap} MB). Parent server remains healthy.'
        code = 'JOB_CRASHED_OR_OOM'
    if stderr_tail:
        msg = f'{msg} Details: {stderr_tail[:220]}'
    return code, msg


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

    tmp_dir = tempfile.mkdtemp(prefix='pdfed_sbx_')
    try:
        if os.name != 'nt':
            os.chmod(tmp_dir, 0o700)
        _write_ipc_envelope(tmp_dir, 'in.json', {'args': list(args), 'kwargs': kwargs}, 'arg')

        ctx = multiprocessing.get_context('spawn')
        proc = ctx.Process(
            target=_sandbox_child_entry,
            args=(module_name, func_name, tmp_dir, mem_cap, int(timeout), script_dir),
            daemon=True,
        )
        proc.start()

        deadline = time.monotonic() + timeout
        mem_cap_bytes = mem_cap * 1024 * 1024 if mem_cap > 0 else 0
        killed_reason = None

        while proc.is_alive():
            if time.monotonic() >= deadline:
                killed_reason = ('JOB_TIMEOUT', 503, f'Heavy PDF job timed out after {int(timeout)}s and was safely aborted.')
                _terminate_child(proc)
                break
            if os.name == 'nt' and mem_cap_bytes > 0 and proc.pid:
                rss = _get_windows_process_rss_bytes(proc.pid)
                if rss > mem_cap_bytes:
                    killed_reason = (
                        'JOB_OOM',
                        503,
                        f'Heavy PDF job exceeded isolated memory cap ({mem_cap} MB; RSS={rss // (1024 * 1024)} MB) and was terminated safely without affecting other users.',
                    )
                    _terminate_child(proc)
                    break
            proc.join(timeout=0.1)

        if killed_reason is not None:
            raise SandboxJobError(killed_reason[2], http_status=killed_reason[1], code=killed_reason[0])

        out_path = os.path.join(tmp_dir, 'out.json')
        if os.path.isfile(out_path):
            msg = _read_ipc_envelope(tmp_dir, 'out.json')
            if msg.get('ok'):
                return msg.get('result')
            raise SandboxJobError(
                msg.get('error', 'Sandboxed PDF job failed'),
                http_status=int(msg.get('http_status', 500)),
                code=msg.get('code', 'JOB_EXCEPTION'),
            )

        code, crash_msg = _format_crash_message(proc.exitcode, mem_cap, _read_stderr_tail(tmp_dir))
        raise SandboxJobError(crash_msg, http_status=503, code=code)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
