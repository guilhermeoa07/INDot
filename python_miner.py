"""Minerador Ravencoin (KawPow) didático em Python puro.

Uso típico (chamado pela GUI ou manualmente):

    python3 python_miner.py --wallet RQ... --worker rig1 \
        --pool-host rvn.2miners.com --pool-port 6060 \
        --api-host 127.0.0.1 --api-port 4067 --cpu-limit 0.9

Recursos:
  * Hash KawPow 100% em Python (com Keccak opcional acelerado por pycryptodome).
  * Cache leve por época salvo em disco para reutilizar entre execuções.
  * Vários processos trabalhadores (multiprocessing) compartilhando o cache
    leve via memória compartilhada, respeitando no máximo 90% dos núcleos.
  * Monitor de uso de CPU: se o processo passar do limite configurado, os
    trabalhadores são levemente pausados entre hashes (throttle cooperativo).
  * Cliente Stratum (2Miners/kawpow-stratum-pool) com reconexão automática.
  * API HTTP local de estatísticas em http://api_host:api_port/stats, consumida
    pela interface gráfica.

AVISO: hash KawPow em Python puro é ordens de grandeza mais lento que CUDA.
Este minerador é educacional; shares são extremamente raros.
"""
from __future__ import annotations

import argparse
import ctypes
import gc
import json
import multiprocessing as mp
import os
import queue
import signal
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import py_kawpow as kawpow
from py_stratum import StratumClient, StratumJob

MASK64 = 0xFFFFFFFFFFFFFFFF
MAX_CPU_FRACTION = 0.90
MAX_MEMORY_FRACTION = 0.90
STATS_VERSION = "1.0"


# ---------------------------------------------------------------------------
# Recursos da máquina
# ---------------------------------------------------------------------------
def total_memory_bytes() -> int:
    """Retorna a memória física total em bytes (sem dependências externas)."""
    try:
        import psutil  # type: ignore

        return int(psutil.virtual_memory().total)
    except Exception:
        pass
    try:
        if hasattr(os, "sysconf") and "SC_PHYS_PAGES" in os.sysconf_names:
            return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except Exception:
        pass
    try:
        if sys.platform == "win32":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullTotalPhys)
    except Exception:
        pass
    return 0


def memory_usage_bytes() -> int:
    """Estimativa do RSS do processo + filhos em bytes (best effort)."""
    try:
        import psutil  # type: ignore

        proc = psutil.Process(os.getpid())
        total = proc.memory_info().rss
        for child in proc.children(recursive=True):
            try:
                total += child.memory_info().rss
            except Exception:
                pass
        return int(total)
    except Exception:
        pass
    try:
        import resource  # indisponível no Windows

        self_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        child_rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        if sys.platform == "darwin":
            return int(self_rss + child_rss)
        return int((self_rss + child_rss) * 1024)
    except Exception:
        return 0


def clamp_cpu_limit(value: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = MAX_CPU_FRACTION
    if v <= 0:
        v = 0.05
    return min(MAX_CPU_FRACTION, v)


def compute_workers(
    cpu_count: int, cpu_limit: float, requested: Optional[int] = None
) -> Tuple[int, float]:
    """Calcula o número de trabalhadores sem nunca ultrapassar o limite."""
    limit = clamp_cpu_limit(cpu_limit)
    count = max(1, int(cpu_count * limit))
    if requested is not None and requested > 0:
        count = min(count, int(requested))
    return max(1, count), limit


# ---------------------------------------------------------------------------
# Estado compartilhado com a API HTTP local
# ---------------------------------------------------------------------------
class StatsState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: Dict[str, Any] = {
            "status": "starting",
            "connected": False,
            "epoch": 0,
            "height": 0,
            "job_id": "",
            "target": "",
            "hashrate": 0.0,
            "hashrate_hs": 0.0,
            "accepted": 0,
            "rejected": 0,
            "pending": 0,
            "uptime": 0,
            "workers": 0,
            "cpu_percent": 0.0,
            "memory_mb": 0.0,
            "cpu_limit_percent": MAX_CPU_FRACTION * 100.0,
            "cache_progress": 0.0,
            "cache_stage": "",
            "total_hashes": 0,
            "keccak_backend": "pycryptodome" if kawpow.HAVE_FAST_KECCAK else "python-puro",
            "error": "",
            "version": STATS_VERSION,
        }

    def update(self, **kwargs: Any) -> None:
        with self._lock:
            self._data.update(kwargs)

    def increment(self, field: str, amount: int = 1) -> None:
        with self._lock:
            self._data[field] = int(self._data.get(field, 0)) + amount

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._data)


class _StatsHandler(BaseHTTPRequestHandler):
    server_version = "RvnPyMinerStats/1.0"

    def do_GET(self) -> None:  # noqa: N802 (API do BaseHTTPRequestHandler)
        state: StatsState = getattr(self.server, "app_state")  # type: ignore[attr-defined]
        body = json.dumps(state.snapshot(), ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 (API do BaseHTTPRequestHandler)
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path != "/stop":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        callback = getattr(self.server, "stop_callback", None)  # type: ignore[attr-defined]
        if callback is not None:
            try:
                callback()
            except Exception:
                pass
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        return


class StatsServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        addr: Tuple[str, int],
        state: StatsState,
        stop_callback: Optional[Any] = None,
    ) -> None:
        super().__init__(addr, _StatsHandler)
        self.app_state = state
        self.stop_callback = stop_callback


def start_stats_server(
    host: str, port: int, state: StatsState, stop_callback: Optional[Any] = None
) -> StatsServer:
    server = StatsServer((host, int(port)), state, stop_callback)
    thread = threading.Thread(target=server.serve_forever, name="stats-http", daemon=True)
    thread.start()
    return server


# ---------------------------------------------------------------------------
# Holder do job atual (thread Stratum -> processo principal)
# ---------------------------------------------------------------------------
class JobHolder:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.job: Optional[Dict[str, Any]] = None
        self.version = 0

    def set_from_job(self, job: StratumJob) -> int:
        with self.lock:
            self.job = job.to_dict()
            self.version += 1
            return self.version

    def get(self) -> Tuple[Optional[Dict[str, Any]], int]:
        with self.lock:
            return self.job, self.version


# ---------------------------------------------------------------------------
# Processo trabalhador
# ---------------------------------------------------------------------------
def worker_main(
    worker_id: int,
    worker_count: int,
    shm_name: str,
    l1_shm_name: str,
    cache_num_items: int,
    full_num_items: int,
    epoch: int,
    job_queue: Any,
    results_queue: Any,
    throttle: Any,
    stop_event: Any,
) -> None:
    """Loop de mineração de um processo trabalhador."""
    from multiprocessing import shared_memory

    cache_shm = None
    l1_shm = None
    cache_view = None
    try:
        cache_shm = shared_memory.SharedMemory(name=shm_name)
        l1_shm = shared_memory.SharedMemory(name=l1_shm_name)
        cache_view = memoryview(cache_shm.buf)
        l1_words = struct.unpack("<%dI" % (len(l1_shm.buf) // 4), l1_shm.buf)
        ctx = kawpow.EpochContext(epoch, cache_view, cache_num_items, full_num_items, l1_words)

        hashes = 0
        cpu_accum = 0.0
        last_report = time.time()
        current_job: Optional[Dict[str, Any]] = None
        job_key: Optional[Tuple[Any, ...]] = None
        seq = 0

        def report(force: bool = False) -> None:
            nonlocal last_report
            now = time.time()
            if force or now - last_report >= 0.25:
                last_report = now
                try:
                    results_queue.put(("stats", worker_id, hashes, cpu_accum))
                except Exception:
                    pass

        while not stop_event.is_set():
            # Recebe jobs novos sem bloquear.
            try:
                while True:
                    new_job = job_queue.get_nowait()
                    if new_job is None:
                        return
                    current_job = new_job
            except queue.Empty:
                pass
            except (EOFError, OSError):
                return

            if current_job is None:
                time.sleep(0.05)
                continue

            key = (
                current_job.get("job_id"),
                current_job.get("header_hex"),
                current_job.get("start_nonce"),
            )
            if key != job_key:
                job_key = key
                seq = 0

            # Throttle cooperativo: pausa curta entre hashes se o processo
            # principal detectar uso de CPU acima do limite.
            try:
                pause = float(throttle.value)
            except Exception:
                pause = 0.0
            if pause > 0:
                time.sleep(pause)

            nonce = (
                int(current_job["start_nonce"]) + worker_id + seq * worker_count
            ) & MASK64
            seq += 1

            c0 = time.process_time()
            try:
                final_hash, mix_hash = kawpow.kawpow_hash(
                    ctx, current_job["header_bytes"], nonce, int(current_job["height"])
                )
            except Exception as exc:  # pragma: no cover - proteção defensiva
                try:
                    results_queue.put(("error", "worker %d: %s" % (worker_id, exc)))
                except Exception:
                    pass
                time.sleep(0.5)
                continue
            cpu_accum += time.process_time() - c0
            hashes += 1

            if kawpow.meets_target(final_hash, int(current_job["target_int"])):
                try:
                    results_queue.put(
                        (
                            "share",
                            {
                                "worker_id": worker_id,
                                "job_id": current_job["job_id"],
                                "header_hex": current_job["header_hex"],
                                "nonce": nonce,
                                "mix_hex": mix_hash.hex(),
                                "final_hex": final_hash.hex(),
                                "height": int(current_job["height"]),
                                "found_at": time.time(),
                            },
                        )
                    )
                except Exception:
                    pass
            report()
        report(force=True)
    finally:
        try:
            if cache_view is not None:
                cache_view.release()
        except Exception:
            pass
        try:
            if cache_shm is not None:
                cache_shm.close()
            if l1_shm is not None:
                l1_shm.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Minerador principal
# ---------------------------------------------------------------------------
class PythonMiner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.cpu_count = os.cpu_count() or 1
        self.state = StatsState()
        self.log_lock = threading.Lock()
        self.job_holder = JobHolder()
        self.stratum: Optional[StratumClient] = None
        self.http_server: Optional[StatsServer] = None
        self.stop_event = threading.Event()
        self.mp_stop: Any = None
        self.processes: List[Any] = []
        self.job_queues: List[Any] = []
        self.results_queue: Any = None
        self.throttle: Any = None
        self.shm_names: List[str] = []
        self._shm_handles: List[Any] = []
        self._throttle_active = False
        self._last_error_logged = ""
        self.active_epoch: Optional[int] = None
        self._warned_epoch: Optional[int] = None

    # ---------------------------------------------------------------- logging
    def log(self, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        with self.log_lock:
            print("[%s] %s" % (ts, message), flush=True)

    # -------------------------------------------------------------- callbacks
    def _on_stratum_log(self, message: str) -> None:
        self.log(message)

    def _on_job(self, job: StratumJob) -> None:
        active = self.active_epoch
        if active is not None and job.epoch != active and self._warned_epoch != job.epoch:
            self._warned_epoch = job.epoch
            self.log(
                "aviso: pool mudou para a época %d (cache atual é da época %d); "
                "reinicie o minerador para preparar o cache da nova época"
                % (job.epoch, active)
            )
        self.job_holder.set_from_job(job)

    def _on_connected(self, ok: bool, reason: str) -> None:
        self.state.update(connected=bool(ok))
        if not ok and reason and reason != "conectando":
            self.state.update(status="connecting" if not self.processes else self.state.snapshot().get("status", "mining"))

    def _on_share_result(self, ok: bool, info: Dict[str, Any], reason: str) -> None:
        if ok:
            self.state.increment("accepted")
            self.state.update(pending=max(0, int(self.state.snapshot().get("pending", 0)) - 1))
            self.log(
                "share accepted: job=%s nonce=0x%016x"
                % (info.get("job_id", "?"), int(info.get("nonce", 0)))
            )
        else:
            self.state.increment("rejected")
            self.state.update(pending=max(0, int(self.state.snapshot().get("pending", 0)) - 1))
            self.log(
                "share rejected: job=%s nonce=0x%016x motivo=%s"
                % (info.get("job_id", "?"), int(info.get("nonce", 0)), reason)
            )

    # ---------------------------------------------------------- preparation
    def _setup_resources(self) -> int:
        workers, limit = compute_workers(
            self.cpu_count, self.args.cpu_limit, self.args.workers
        )
        mem_total = total_memory_bytes()
        # Estimativa conservadora: cache leve + 60 MB por worker + 80 MB base.
        estimated = 120 * 1024 * 1024 + workers * 60 * 1024 * 1024
        if mem_total > 0:
            mem_budget = int(mem_total * MAX_MEMORY_FRACTION)
            while workers > 1 and estimated > mem_budget:
                workers -= 1
                estimated = 120 * 1024 * 1024 + workers * 60 * 1024 * 1024
            if estimated > mem_budget:
                raise RuntimeError(
                    "memória insuficiente para respeitar o limite de 90%% "
                    "(estimado %.0f MB, orçamento %.0f MB)"
                    % (estimated / 1e6, mem_budget / 1e6)
                )
        self.state.update(
            workers=workers,
            cpu_limit_percent=limit * 100.0,
        )
        self.log(
            "workers: %d de %d núcleos lógicos (limite configurado %.0f%%; teto rígido 90%%)"
            % (workers, self.cpu_count, limit * 100.0)
        )
        self.log(
            "Keccak: %s%s"
            % (
                "pycryptodome (acelerado)" if kawpow.HAVE_FAST_KECCAK else "Python puro",
                "" if kawpow.HAVE_FAST_KECCAK else " — instale pycryptodome para acelerar bastante",
            )
        )
        if not kawpow.HAVE_FAST_KECCAK:
            self.log(
                "aviso: sem pycryptodome, gerar o cache leve da época pode levar dezenas de minutos. "
                "O hash KawPow continua em Python; pycryptodome só acelera o Keccak."
            )
        return workers

    def _cache_dir(self) -> Optional[str]:
        if self.args.no_disk_cache:
            return None
        if self.args.cache_dir:
            return self.args.cache_dir
        return str(Path(__file__).resolve().parent / "cache")

    def _progress(self, stage: str, done: int, total: int) -> None:
        total = max(1, int(total))
        pct = min(100.0, 100.0 * float(done) / float(total))
        self.state.update(cache_stage=stage, cache_progress=pct)
        labels = {
            "cache_init": "gerando cache leve",
            "cache_round_1": "embaralhando cache (1/3)",
            "cache_round_2": "embaralhando cache (2/3)",
            "cache_round_3": "embaralhando cache (3/3)",
            "cache_loaded": "carregando cache do disco",
            "cache_saved": "salvando cache no disco",
            "cache_done": "cache leve pronto",
            "l1_cache": "gerando L1 cache (16 KiB)",
            "l1_loaded": "carregando L1 cache do disco",
        }
        label = labels.get(stage, stage)
        if stage in ("cache_loaded", "l1_loaded", "cache_saved", "cache_done"):
            self.log("cache: %s" % label)
            return
        step = 5.0
        bucket = int(pct // step)
        last_bucket = getattr(self, "_last_progress_bucket", -1)
        if bucket != last_bucket or pct >= 100.0:
            self._last_progress_bucket = bucket
            self.log("cache: %s %.0f%% (%d/%d)" % (label, pct, done, total))

    # ------------------------------------------------------------ main run
    def run(self) -> int:
        args = self.args
        # API HTTP de estatísticas primeiro (a GUI já consegue acompanhar).
        try:
            self.http_server = start_stats_server(
                args.api_host, args.api_port, self.state, stop_callback=self.stop_event.set
            )
        except Exception as exc:
            self.log("erro: não foi possível abrir a API de estatísticas em %s:%d: %s" % (args.api_host, args.api_port, exc))
            return 2
        self.log(
            "API de estatísticas local em http://%s:%d/stats" % (args.api_host, args.api_port)
        )

        workers_target = self._setup_resources()

        # Stratum em thread separada.
        self.stratum = StratumClient(
            wallet=args.wallet,
            worker=args.worker,
            host=args.pool_host,
            port=args.pool_port,
            password=args.pool_password,
            use_ssl=args.ssl,
            on_job=self._on_job,
            on_share_result=self._on_share_result,
            on_connected=self._on_connected,
            log=self._on_stratum_log,
        )
        self.state.update(status="connecting")
        self.stratum.start()

        # Espera o primeiro job para descobrir a época (epoch).
        self.log("aguardando o primeiro job do pool...")
        job: Optional[Dict[str, Any]] = None
        while not self.stop_event.is_set():
            job, _version = self.job_holder.get()
            if job is not None:
                break
            time.sleep(0.1)
        if job is None:
            return 0

        epoch = int(job.get("epoch", 0))
        height = int(job.get("height", 0))
        self.active_epoch = epoch
        self.state.update(
            status="building_cache",
            epoch=epoch,
            height=height,
            job_id=str(job.get("job_id", "")),
            target=str(job.get("target_hex", "")),
            cache_progress=0.0,
        )
        self.log(
            "job: height=%d epoch=%d job_id=%s target=%s"
            % (height, epoch, job.get("job_id"), job.get("target_hex"))
        )

        # Sanidade: seed hash do pool deve bater com o da época calculada.
        seed_hex = str(job.get("seed_hex", "")).lower()
        try:
            expected_seed = kawpow.calculate_epoch_seed(epoch).hex()
            if len(seed_hex) == 64 and seed_hex != expected_seed:
                self.log(
                    "aviso: seed hash do pool difere do calculado para a época %d "
                    "(pool=%s... calculado=%s...)" % (epoch, seed_hex[:12], expected_seed[:12])
                )
        except Exception:
            pass

        self.log(
            "preparando época %d (cache leve ~%.0f MB; DAG completo seria ~%.1f GB e NÃO será alocado)"
            % (
                epoch,
                kawpow.calculate_light_cache_num_items(epoch) * 64 / 1e6,
                kawpow.calculate_full_dataset_num_items(epoch) * 128 / 1e9,
            )
        )
        t0 = time.time()
        cache_dir = self._cache_dir()
        try:
            ctx = kawpow.build_epoch_context(
                epoch,
                progress=self._progress,
                cache_dir=cache_dir,
                use_disk_cache=bool(cache_dir),
            )
        except Exception as exc:
            self.state.update(status="error", error=str(exc))
            self.log("erro: falha ao preparar o cache da época: %s" % exc)
            self.stratum.stop()
            return 1
        self.log(
            "cache: época %d pronta em %.1f s (%d itens no cache leve)"
            % (epoch, time.time() - t0, ctx.cache_num_items)
        )

        # Memória compartilhada: cache leve + L1 cache (16 KiB).
        try:
            self._start_workers(workers_target, ctx)
        except Exception as exc:
            self.state.update(status="error", error=str(exc))
            self.log("erro: falha ao iniciar trabalhadores: %s" % exc)
            self._stop_workers()
            self._cleanup_workers()
            if self.stratum is not None:
                self.stratum.stop()
            self._shutdown_http()
            return 1
        finally:
            # Libera as cópias locais; os workers usam a memória compartilhada.
            try:
                ctx.cache = b""
                del ctx
                gc.collect()
            except Exception:
                pass

        self.state.update(
            status="mining",
            cache_progress=100.0,
            cache_stage="pronto",
            total_hashes=0,
        )
        self.log("mineração iniciada (KawPow em Python; hashrate será baixo)")

        try:
            self._supervise()
        except KeyboardInterrupt:
            self.log("interrompido pelo usuário")
        finally:
            self.stop_event.set()
            self._stop_workers()
            if self.stratum is not None:
                self.stratum.stop()
            self._shutdown_http()
            self._cleanup_workers()
            self.log("minerador encerrado")
        return 0

    # ------------------------------------------------------------ workers
    def _start_workers(self, worker_count: int, ctx: kawpow.EpochContext) -> None:
        from multiprocessing import shared_memory

        cache_bytes = len(ctx.cache)
        cache_name = "rvnkawpow_%d_cache" % os.getpid()
        l1_name = "rvnkawpow_%d_l1" % os.getpid()
        for stale_name in (cache_name, l1_name):
            try:
                stale = shared_memory.SharedMemory(name=stale_name)
                stale.close()
                stale.unlink()
            except Exception:
                pass
        shm = shared_memory.SharedMemory(create=True, size=cache_bytes, name=cache_name)
        try:
            shm.buf[:cache_bytes] = ctx.cache
        except Exception:
            shm.close()
            shm.unlink()
            raise
        self.shm_names.append(shm.name)
        l1_bytes = struct.pack("<%dI" % len(ctx.l1_words), *ctx.l1_words)
        l1_shm = shared_memory.SharedMemory(create=True, size=len(l1_bytes), name=l1_name)
        try:
            l1_shm.buf[: len(l1_bytes)] = l1_bytes
        except Exception:
            l1_shm.close()
            l1_shm.unlink()
            shm.close()
            shm.unlink()
            raise
        self.shm_names.append(l1_shm.name)
        # Mantém os handles abertos no processo principal: no Windows o bloco
        # de memória compartilhada deixaria de existir se todos fossem fechados
        # antes de os filhos abrirem pelo nome.
        self._shm_handles.extend([shm, l1_shm])

        mp_ctx = mp.get_context()
        self.mp_stop = mp_ctx.Event()
        self.throttle = mp_ctx.Value("d", 0.0)
        self.results_queue = mp_ctx.Queue()
        self.job_queues = []
        self.processes = []
        for worker_id in range(worker_count):
            job_q = mp_ctx.Queue()
            self.job_queues.append(job_q)
            proc = mp_ctx.Process(
                target=worker_main,
                name="kawpow-worker-%d" % worker_id,
                args=(
                    worker_id,
                    worker_count,
                    shm.name,
                    l1_shm.name,
                    ctx.cache_num_items,
                    ctx.full_num_items,
                    ctx.epoch,
                    job_q,
                    self.results_queue,
                    self.throttle,
                    self.mp_stop,
                ),
                daemon=True,
            )
            proc.start()
            self.processes.append(proc)

    def _stop_workers(self) -> None:
        try:
            if self.mp_stop is not None:
                self.mp_stop.set()
        except Exception:
            pass
        for q in self.job_queues:
            try:
                q.put_nowait(None)
            except Exception:
                pass
        for proc in self.processes:
            try:
                proc.join(timeout=2.0)
            except Exception:
                pass
        for proc in self.processes:
            try:
                if proc.is_alive():
                    proc.terminate()
                    proc.join(timeout=1.0)
            except Exception:
                pass
        self.processes = []

    def _cleanup_workers(self) -> None:
        for shm in list(self._shm_handles):
            try:
                shm.close()
            except Exception:
                pass
            try:
                shm.unlink()
            except Exception:
                pass
        self._shm_handles = []
        if self.shm_names:
            for name in list(self.shm_names):
                try:
                    from multiprocessing import shared_memory

                    shm = shared_memory.SharedMemory(name=name)
                    shm.close()
                    shm.unlink()
                except Exception:
                    pass
        self.shm_names = []

    def _shutdown_http(self) -> None:
        if self.http_server is not None:
            try:
                self.http_server.shutdown()
                self.http_server.server_close()
            except Exception:
                pass
            self.http_server = None

    # ---------------------------------------------------------- supervise
    def _supervise(self) -> None:
        limit_fraction = clamp_cpu_limit(self.args.cpu_limit)
        worker_stats: Dict[int, Tuple[int, float]] = {}
        total_hashes = 0
        last_broadcast_version = -1
        mining_started = time.time()
        prev_cpu_time = time.process_time()
        last_sample = time.time()
        last_mem_sample = 0.0
        settled_prev_job: Optional[Dict[str, Any]] = None

        while not self.stop_event.is_set():
            # 1) Publica novos jobs aos trabalhadores quando chegam do pool.
            job, version = self.job_holder.get()
            if job is not None and version != last_broadcast_version:
                last_broadcast_version = version
                for q in self.job_queues:
                    try:
                        q.put_nowait(job)
                    except Exception:
                        pass
                # Loga apenas mudanças de job_id/altura (não updates de target).
                signature = (job.get("job_id"), job.get("height"), job.get("start_nonce"))
                if signature != settled_prev_job:
                    settled_prev_job = signature
                    self.log(
                        "job: novo trabalho height=%s epoch=%s job_id=%s"
                        % (job.get("height"), job.get("epoch"), job.get("job_id"))
                    )
                self.state.update(
                    height=int(job.get("height", 0)),
                    job_id=str(job.get("job_id", "")),
                    target=str(job.get("target_hex", "")),
                    epoch=int(job.get("epoch", 0)),
                )

            # 2) Consome estatísticas e shares dos trabalhadores.
            while True:
                try:
                    item = self.results_queue.get_nowait()
                except queue.Empty:
                    break
                except (EOFError, OSError):
                    break
                kind = item[0]
                if kind == "stats":
                    _kind, wid, hashes, cpu_accum = item
                    worker_stats[wid] = (int(hashes), float(cpu_accum))
                elif kind == "share":
                    share = item[1]
                    snap = self.state.snapshot()
                    self.state.update(pending=int(snap.get("pending", 0)) + 1)
                    self.log(
                        "share encontrado! nonce=0x%016x job=%s — enviando ao pool..."
                        % (int(share["nonce"]), share.get("job_id"))
                    )
                    if self.stratum is not None:
                        self.stratum.submit_share(
                            job_id=share["job_id"],
                            header_hex=share["header_hex"],
                            nonce=int(share["nonce"]),
                            mix_hex=share["mix_hex"],
                        )
                elif kind == "error":
                    self.log("erro: %s" % (item[1],))

            now = time.time()
            if now - last_sample >= 1.0:
                dt = max(1e-6, now - last_sample)
                last_sample = now

                total_hashes = sum(v[0] for v in worker_stats.values())
                total_worker_cpu = sum(v[1] for v in worker_stats.values())
                parent_cpu = time.process_time()
                total_cpu = total_worker_cpu + parent_cpu
                # Fração média de CPU da máquina no intervalo.
                cpu_fraction = (total_cpu - prev_cpu_time) / (dt * self.cpu_count)
                prev_cpu_time = total_cpu

                # Hashrate médio desde o início: os hashes em Python puro podem
                # levar segundos, então uma janela curta mostraria zero quase sempre.
                hashrate = total_hashes / max(1.0, now - mining_started)

                # Throttle cooperativo se o uso real passar do limite.
                current_throttle = 0.0
                try:
                    current_throttle = float(self.throttle.value)
                except Exception:
                    pass
                if cpu_fraction > limit_fraction + 0.01:
                    current_throttle = min(0.25, current_throttle + 0.02)
                elif current_throttle > 0:
                    current_throttle = max(0.0, current_throttle - 0.01)
                if self.throttle is not None:
                    try:
                        self.throttle.value = current_throttle
                    except Exception:
                        pass
                if current_throttle > 0 and not self._throttle_active:
                    self._throttle_active = True
                    self.log(
                        "limite de CPU atingido (%.0f%% > %.0f%%); ativando throttle suave"
                        % (cpu_fraction * 100.0, limit_fraction * 100.0)
                    )
                elif current_throttle <= 0 and self._throttle_active:
                    self._throttle_active = False

                mem_mb = 0.0
                if now - last_mem_sample >= 3.0:
                    last_mem_sample = now
                    mem_mb = memory_usage_bytes() / 1e6
                elif "memory_mb" in self.state.snapshot():
                    mem_mb = float(self.state.snapshot().get("memory_mb", 0.0))

                snap = self.state.snapshot()
                status = "mining" if snap.get("status") in ("mining", "connecting") else snap.get("status", "mining")
                if self.processes:
                    status = "mining"
                self.state.update(
                    status=status,
                    hashrate=hashrate,
                    hashrate_hs=hashrate,
                    uptime=int(now - mining_started),
                    total_hashes=total_hashes,
                    cpu_percent=round(max(0.0, cpu_fraction) * 100.0, 1),
                    memory_mb=round(mem_mb, 1),
                    pending=max(0, int(snap.get("pending", 0)) - 0),
                )
            # 3) Verifica se algum trabalhador morreu inesperadamente.
            if self.processes and not any(p.is_alive() for p in self.processes):
                self.log("erro: todos os trabalhadores encerraram")
                self.state.update(status="error", error="trabalhadores encerrados")
                break

            time.sleep(0.1)

        # Pequena janela para o pool responder antes de sair.
        time.sleep(0.2)
        self._stop_workers()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Minerador Ravencoin KawPow didático em Python puro")
    p.add_argument("--wallet", required=True, help="endereço RVN (ex.: RQ...)")
    p.add_argument("--worker", default="rig1", help="nome do worker")
    p.add_argument("--pool-host", default="rvn.2miners.com")
    p.add_argument("--pool-port", type=int, default=6060)
    p.add_argument("--pool-password", default="x")
    p.add_argument("--api-host", default="127.0.0.1")
    p.add_argument("--api-port", type=int, default=4067)
    p.add_argument(
        "--cpu-limit",
        type=float,
        default=MAX_CPU_FRACTION,
        help="fração máxima de CPU (0-0.90; padrão 0.90; nunca ultrapassa 0.90)",
    )
    p.add_argument("--workers", type=int, default=0, help="número de processos (limitado pelo teto de 90%)")
    p.add_argument("--cache-dir", default="", help="pasta para salvar/carregar cache leve por época")
    p.add_argument("--no-disk-cache", action="store_true", help="não salvar nem carregar cache do disco")
    p.add_argument("--ssl", action="store_true", help="usar TLS na conexão Stratum")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.wallet:
        print("erro: --wallet é obrigatório", file=sys.stderr)
        return 2
    miner = PythonMiner(args)

    def _handle_signal(signum: int, frame: Any) -> None:
        miner.log("sinal %d recebido; encerrando..." % signum)
        miner.stop_event.set()

    try:
        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
    except Exception:
        pass
    try:
        return miner.run()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
