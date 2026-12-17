"""Adaptadores para mineradores de Ravencoin (KawPow).

Inclui adaptadores para mineradores nativos (T-Rex, lolMiner, SRBMiner-MULTI,
TeamRedMiner), para o modo didático em Python puro (python_miner.py) e para o
modo DEMO. Cada adaptador monta a linha de comando e normaliza as estatísticas
expostas pela API HTTP local do minerador.
"""
from __future__ import annotations

import json
import math
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class MinerStats:
    """Estatísticas normalizadas do minerador."""

    hashrate_hs: float = 0.0
    accepted: int = 0
    rejected: int = 0
    uptime_s: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        if isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _count(value: Any) -> int:
    """Conta shares quando o campo vem como inteiro ou lista por GPU."""
    if isinstance(value, list):
        return sum(_as_int(item) for item in value)
    return _as_int(value)


def _scale_hashrate(value: float, unit: str) -> float:
    """Converte um hashrate para H/s de acordo com a unidade informada."""
    unit = (unit or "").strip().lower().replace(" ", "")
    if unit in ("gh/s", "ghs", "g"):
        return value * 1_000_000_000.0
    if unit in ("mh/s", "mhs", "m"):
        return value * 1_000_000.0
    if unit in ("kh/s", "khs", "k"):
        return value * 1_000.0
    return value


class MinerAdapter:
    """Interface comum aos mineradores."""

    name: str = "base"

    def build_command(self, cfg: Dict[str, Any]) -> List[str]:
        raise NotImplementedError

    def stats_url(self, cfg: Dict[str, Any]) -> str:
        raise NotImplementedError

    def parse_stats(self, data: Dict[str, Any]) -> MinerStats:
        raise NotImplementedError


class TrexAdapter(MinerAdapter):
    name = "t-rex"

    def build_command(self, cfg: Dict[str, Any]) -> List[str]:
        wallet = str(cfg.get("wallet", "")).strip()
        worker = str(cfg.get("worker", "")).strip()
        pool_host = str(cfg.get("pool_host", "")).strip()
        pool_port = _as_int(cfg.get("pool_port", 0))
        pool_password = str(cfg.get("pool_password", "x"))
        miner_path = str(cfg.get("miner_path", "t-rex"))
        api_host = str(cfg.get("api_host", "127.0.0.1"))
        api_port = _as_int(cfg.get("api_port", 4068))
        extra_args = [str(a) for a in (cfg.get("extra_args") or [])]

        user = f"{wallet}.{worker}" if worker else wallet
        cmd = [
            miner_path,
            "-a",
            "kawpow",
            "-o",
            f"stratum+tcp://{pool_host}:{pool_port}",
            "-u",
            user,
            "-p",
            pool_password,
            "--api-bind-http",
            f"{api_host}:{api_port}",
        ]
        cmd.extend(extra_args)
        return cmd

    def stats_url(self, cfg: Dict[str, Any]) -> str:
        api_host = cfg.get("api_host", "127.0.0.1")
        api_port = _as_int(cfg.get("api_port", 4068))
        return f"http://{api_host}:{api_port}/summary"

    def parse_stats(self, data: Dict[str, Any]) -> MinerStats:
        try:
            shares = data.get("shares") or {}
            if not isinstance(shares, dict):
                shares = {}
            return MinerStats(
                hashrate_hs=_as_float(data.get("hashrate")),
                accepted=_count(shares.get("accepted", data.get("accepted_count", 0))),
                rejected=_count(shares.get("rejected", data.get("rejected_count", 0))),
                uptime_s=_as_int(data.get("uptime", 0)),
                raw=data if isinstance(data, dict) else {},
            )
        except Exception:
            return MinerStats(raw=data if isinstance(data, dict) else {})


class LolMinerAdapter(MinerAdapter):
    name = "lolminer"

    def build_command(self, cfg: Dict[str, Any]) -> List[str]:
        wallet = str(cfg.get("wallet", "")).strip()
        worker = str(cfg.get("worker", "")).strip()
        pool_host = str(cfg.get("pool_host", "")).strip()
        pool_port = _as_int(cfg.get("pool_port", 0))
        pool_password = str(cfg.get("pool_password", "x"))
        miner_path = str(cfg.get("miner_path", "lolMiner"))
        api_host = str(cfg.get("api_host", "127.0.0.1"))
        api_port = _as_int(cfg.get("api_port", 4068))
        extra_args = [str(a) for a in (cfg.get("extra_args") or [])]

        user = f"{wallet}.{worker}" if worker else wallet
        cmd = [
            miner_path,
            "--algo",
            "KAWPOW",
            "--pool",
            f"{pool_host}:{pool_port}",
            "--user",
            user,
            "--pass",
            pool_password,
            "--apihost",
            api_host,
            "--apiport",
            str(api_port),
        ]
        cmd.extend(extra_args)
        return cmd

    def stats_url(self, cfg: Dict[str, Any]) -> str:
        api_host = cfg.get("api_host", "127.0.0.1")
        api_port = _as_int(cfg.get("api_port", 4068))
        return f"http://{api_host}:{api_port}/summary"

    def parse_stats(self, data: Dict[str, Any]) -> MinerStats:
        try:
            total_hashrate = 0.0
            for worker in data.get("Workers", []) or []:
                if not isinstance(worker, dict):
                    continue
                hr = _as_float(worker.get("Hashrate"))
                unit = str(worker.get("HashrateUnit", "H/s"))
                total_hashrate += _scale_hashrate(hr, unit)

            session = data.get("Session") or {}
            if not isinstance(session, dict):
                session = {}
            accepted = _count(session.get("Accepted", 0))
            rejected = _count(session.get("Rejected", 0))

            # Em algumas versões Startup é timestamp Unix; em outras é duração.
            uptime = 0
            startup = session.get("Startup")
            if isinstance(startup, (int, float)) and startup > 1_000_000_000:
                uptime = max(0, int(time.time() - float(startup)))
            else:
                uptime = _as_int(session.get("StartupTime", 0))

            return MinerStats(
                hashrate_hs=total_hashrate,
                accepted=accepted,
                rejected=rejected,
                uptime_s=uptime,
                raw=data,
            )
        except Exception:
            return MinerStats(raw=data if isinstance(data, dict) else {})


class SRBMinerAdapter(MinerAdapter):
    name = "srbminer"

    def build_command(self, cfg: Dict[str, Any]) -> List[str]:
        wallet = str(cfg.get("wallet", "")).strip()
        worker = str(cfg.get("worker", "")).strip() or "rig"
        pool_host = str(cfg.get("pool_host", "")).strip()
        pool_port = _as_int(cfg.get("pool_port", 0))
        pool_password = str(cfg.get("pool_password", "x"))
        miner_path = str(cfg.get("miner_path", "SRBMiner-MULTI"))
        api_port = _as_int(cfg.get("api_port", 4068))
        extra_args = [str(a) for a in (cfg.get("extra_args") or [])]

        user = f"{wallet}.{worker}" if worker else wallet
        cmd = [
            miner_path,
            "--algorithm",
            "kawpow",
            "--pool",
            f"{pool_host}:{pool_port}",
            "--wallet",
            user,
            "--password",
            pool_password,
            "--api-enable",
            "--api-port",
            str(api_port),
            "--api-rig-id",
            worker,
        ]
        cmd.extend(extra_args)
        return cmd

    def stats_url(self, cfg: Dict[str, Any]) -> str:
        api_host = cfg.get("api_host", "127.0.0.1")
        api_port = _as_int(cfg.get("api_port", 4068))
        return f"http://{api_host}:{api_port}/"

    def parse_stats(self, data: Dict[str, Any]) -> MinerStats:
        try:
            hashrate_raw = data.get("hashrate", 0)
            hashrate = 0.0
            if isinstance(hashrate_raw, (int, float)):
                hashrate = float(hashrate_raw)
            elif isinstance(hashrate_raw, list):
                hashrate = sum(_as_float(x) for x in hashrate_raw)
            elif isinstance(hashrate_raw, dict):
                total = hashrate_raw.get("total", 0)
                if isinstance(total, list):
                    hashrate = sum(_as_float(x) for x in total)
                else:
                    hashrate = _as_float(total)

            shares = data.get("shares") or {}
            if not isinstance(shares, dict):
                shares = {}
            accepted = _count(shares.get("accepted", 0))
            rejected = _count(shares.get("rejected", 0))
            uptime = _as_int(data.get("uptime", data.get("runtime", 0)))

            return MinerStats(
                hashrate_hs=hashrate,
                accepted=accepted,
                rejected=rejected,
                uptime_s=uptime,
                raw=data,
            )
        except Exception:
            return MinerStats(raw=data if isinstance(data, dict) else {})


class TeamRedMinerAdapter(MinerAdapter):
    name = "teamredminer"

    def build_command(self, cfg: Dict[str, Any]) -> List[str]:
        wallet = str(cfg.get("wallet", "")).strip()
        worker = str(cfg.get("worker", "")).strip()
        pool_host = str(cfg.get("pool_host", "")).strip()
        pool_port = _as_int(cfg.get("pool_port", 0))
        pool_password = str(cfg.get("pool_password", "x"))
        miner_path = str(cfg.get("miner_path", "teamredminer"))
        api_host = str(cfg.get("api_host", "127.0.0.1"))
        api_port = _as_int(cfg.get("api_port", 4068))
        extra_args = [str(a) for a in (cfg.get("extra_args") or [])]

        user = f"{wallet}.{worker}" if worker else wallet
        cmd = [
            miner_path,
            "-a",
            "kawpow",
            "-o",
            f"stratum+tcp://{pool_host}:{pool_port}",
            "-u",
            user,
            "-p",
            pool_password,
            "--api_listen",
            f"{api_host}:{api_port}",
        ]
        cmd.extend(extra_args)
        return cmd

    def stats_url(self, cfg: Dict[str, Any]) -> str:
        api_host = cfg.get("api_host", "127.0.0.1")
        api_port = _as_int(cfg.get("api_port", 4068))
        return f"http://{api_host}:{api_port}/summary"

    def parse_stats(self, data: Dict[str, Any]) -> MinerStats:
        try:
            summary = data.get("SUMMARY") or []
            if not summary:
                return MinerStats(raw=data)
            item = summary[0] if isinstance(summary, list) else summary
            if not isinstance(item, dict):
                return MinerStats(raw=data)

            hashrate = 0.0
            for key in ("Kawpow", "MHS", "Hashrate"):
                if key in item:
                    value = _as_float(item[key])
                    # TeamRedMiner reporta Kawpow/MHS em MH/s.
                    hashrate = value * 1_000_000.0 if key in ("Kawpow", "MHS") else value
                    break

            return MinerStats(
                hashrate_hs=hashrate,
                accepted=_count(item.get("Accepted", 0)),
                rejected=_count(item.get("Rejected", 0)),
                uptime_s=_as_int(item.get("Elapsed", 0)),
                raw=data,
            )
        except Exception:
            return MinerStats(raw=data if isinstance(data, dict) else {})


PYTHON_CPU_LIMIT_DEFAULT = 90.0
PYTHON_CPU_LIMIT_MAX = 90.0
PYTHON_CPU_LIMIT_MIN = 5.0


def clamp_python_cpu_percent(value: Any) -> float:
    """Normaliza o limite de CPU (%) do minerador Python (5% a 90%)."""
    try:
        percent = float(value)
    except (TypeError, ValueError):
        percent = PYTHON_CPU_LIMIT_DEFAULT
    if percent <= 0:
        percent = PYTHON_CPU_LIMIT_DEFAULT
    return max(PYTHON_CPU_LIMIT_MIN, min(PYTHON_CPU_LIMIT_MAX, percent))


def python_miner_script_path() -> Path:
    return Path(__file__).resolve().parent / "python_miner.py"


class PythonAdapter(MinerAdapter):
    """Minerador didático em Python puro (processo separado, CPU limitada)."""

    name = "python"

    def build_command(self, cfg: Dict[str, Any]) -> List[str]:
        wallet = str(cfg.get("wallet", "")).strip()
        worker = str(cfg.get("worker", "")).strip() or "rig1"
        pool_host = str(cfg.get("pool_host", "")).strip()
        pool_port = _as_int(cfg.get("pool_port", 0))
        pool_password = str(cfg.get("pool_password", "x"))
        api_host = str(cfg.get("api_host", "127.0.0.1"))
        api_port = _as_int(cfg.get("api_port", 4067))
        cpu_percent = clamp_python_cpu_percent(
            cfg.get("python_cpu_limit_percent", PYTHON_CPU_LIMIT_DEFAULT)
        )
        script = str(cfg.get("python_miner_script") or python_miner_script_path())

        cmd = [
            sys.executable or "python3",
            "-u",
            script,
            "--wallet",
            wallet,
            "--worker",
            worker,
            "--pool-host",
            pool_host,
            "--pool-port",
            str(pool_port),
            "--pool-password",
            pool_password,
            "--api-host",
            api_host,
            "--api-port",
            str(api_port),
            "--cpu-limit",
            f"{cpu_percent / 100.0:.2f}",
        ]
        # extra_args é compartilhado entre os modos; para o modo Python só
        # repassamos opções conhecidas e seguras do python_miner.py.
        extra_args = [str(a) for a in (cfg.get("extra_args") or [])]
        for arg in extra_args:
            if arg in ("--ssl", "--no-disk-cache"):
                cmd.append(arg)
        return cmd

    def stats_url(self, cfg: Dict[str, Any]) -> str:
        api_host = cfg.get("api_host", "127.0.0.1")
        api_port = _as_int(cfg.get("api_port", 4067))
        return f"http://{api_host}:{api_port}/stats"

    def parse_stats(self, data: Dict[str, Any]) -> MinerStats:
        try:
            return MinerStats(
                hashrate_hs=_as_float(data.get("hashrate_hs", data.get("hashrate", 0.0))),
                accepted=_as_int(data.get("accepted", 0)),
                rejected=_as_int(data.get("rejected", 0)),
                uptime_s=_as_int(data.get("uptime", 0)),
                raw=data if isinstance(data, dict) else {},
            )
        except Exception:
            return MinerStats(raw=data if isinstance(data, dict) else {})


def request_python_stop(cfg: Dict[str, Any], timeout: float = 2.0) -> bool:
    """Pede ao minerador Python que encerre com limpeza via POST /stop."""
    api_host = str(cfg.get("api_host", "127.0.0.1") or "127.0.0.1")
    api_port = _as_int(cfg.get("api_port", 4067))
    url = f"http://{api_host}:{api_port}/stop"
    req = urllib.request.Request(
        url,
        data=b"",
        headers={"Accept": "application/json", "User-Agent": "rvn-miner-gui/1.0"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            resp.read()
        return True
    except Exception:
        return False


class DemoAdapter(MinerAdapter):
    """Adaptador de demonstração: simula estatísticas para testar a interface."""

    name = "demo"

    def __init__(self) -> None:
        self._started_at: Optional[float] = None

    def build_command(self, cfg: Dict[str, Any]) -> List[str]:
        return []

    def stats_url(self, cfg: Dict[str, Any]) -> str:
        return ""

    def parse_stats(self, data: Dict[str, Any]) -> MinerStats:
        now = time.time()
        if self._started_at is None:
            self._started_at = now
        elapsed = max(0, int(now - self._started_at))
        hashrate = 30_000_000.0 * (0.95 + 0.10 * math.sin(now / 3.0))
        return MinerStats(
            hashrate_hs=hashrate,
            accepted=max(0, elapsed // 5),
            rejected=max(0, elapsed // 120),
            uptime_s=elapsed,
            raw={"demo": True},
        )


_ADAPTERS = {
    "t-rex": TrexAdapter,
    "trex": TrexAdapter,
    "t_rex": TrexAdapter,
    "lolminer": LolMinerAdapter,
    "lol": LolMinerAdapter,
    "srbminer": SRBMinerAdapter,
    "srb": SRBMinerAdapter,
    "teamredminer": TeamRedMinerAdapter,
    "trm": TeamRedMinerAdapter,
    "python": PythonAdapter,
    "py": PythonAdapter,
    "python-kawpow": PythonAdapter,
    "demo": DemoAdapter,
}


def get_adapter(kind: str) -> MinerAdapter:
    """Retorna uma instância do adaptador correspondente ao nome."""
    normalized = (kind or "").strip().lower()
    cls = _ADAPTERS.get(normalized)
    if cls is None:
        raise ValueError(f"Minerador desconhecido: {kind!r}")
    return cls()


def fetch_miner_stats(
    adapter: MinerAdapter,
    cfg: Dict[str, Any],
    timeout: float = 5.0,
) -> MinerStats:
    """Consulta a API HTTP local do minerador e devolve MinerStats.

    Em modo demo, apenas simula estatísticas. Lança exceção em falhas de rede
    para que a interface possa exibir o status como offline.
    """
    if adapter.name == "demo":
        return adapter.parse_stats({})

    url = adapter.stats_url(cfg)
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "rvn-miner-gui/1.0"},
        method="GET",
    )
    # Ignora proxies do ambiente para a API local do minerador.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    data = json.loads(raw)
    if not isinstance(data, dict):
        data = {"raw": data}
    return adapter.parse_stats(data)
