"""Serviços de carteira: estatísticas de pool e RPC do nó Ravencoin."""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

USER_AGENT = "rvn-miner-gui/1.0"


@dataclass
class PoolStats:
    """Estatísticas normalizadas de um pool de mineração."""

    balance_rvn: float = 0.0
    paid_rvn: float = 0.0
    workers: int = 0
    current_hashrate_hs: float = 0.0
    network_hashrate_hs: float = 0.0
    raw: Dict[str, Any] = field(default_factory=dict)
    error: str = ""


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, (list, tuple)):
        return len(value)
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _first_float(*values: Any) -> float:
    for value in values:
        if value is not None:
            return _to_float(value)
    return 0.0


def _normalize_pool(data: Dict[str, Any], host: str) -> PoolStats:
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else data

    balance = _first_float(
        stats.get("balance"),
        stats.get("unpaid"),
        stats.get("pending"),
        stats.get("balance_rvn"),
    )
    paid = _first_float(
        stats.get("paid"),
        stats.get("totalPaid"),
        stats.get("paidOut"),
        stats.get("paid_rvn"),
    )
    workers = _to_int(
        stats.get("workers")
        if stats.get("workers") is not None
        else stats.get("workerCount", stats.get("activeWorkers", 0))
    )
    current = _first_float(
        stats.get("currentHashrate"),
        stats.get("hashrate"),
        stats.get("current_hashrate"),
        stats.get("hashRate"),
    )
    network = _first_float(
        stats.get("networkHashrate"),
        stats.get("network_hashrate"),
        stats.get("network_hashrate_hs"),
    )

    # HeroMiners retorna saldos em unidades atômicas (1 RVN = 1e8).
    if "herominers" in host:
        if balance > 1_000_000:
            balance /= 100_000_000.0
        if paid > 1_000_000:
            paid /= 100_000_000.0

    return PoolStats(
        balance_rvn=balance,
        paid_rvn=paid,
        workers=workers,
        current_hashrate_hs=current,
        network_hashrate_hs=network,
        raw=data,
    )


def fetch_pool_stats(url_template: str, wallet: str, timeout: float = 10.0) -> PoolStats:
    """Busca as estatísticas do pool para a carteira informada.

    ``url_template`` pode conter o marcador ``{wallet}``. Em qualquer falha de
    rede/HTTP/JSON retorna ``PoolStats(error=...)`` sem lançar exceção.
    """
    if not url_template:
        return PoolStats(error="URL de estatísticas do pool não configurada")

    try:
        url = url_template.replace("{wallet}", urllib.parse.quote(wallet, safe=""))
        host = urllib.parse.urlparse(url).netloc.lower()
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                return PoolStats(error=f"HTTP {status}", raw={"status": status})
            body = resp.read().decode("utf-8", "replace")
        data = json.loads(body)
    except urllib.error.HTTPError as exc:
        # Muitos pools respondem 404 para carteira ainda sem histórico de mineração.
        if exc.code == 404:
            return PoolStats(raw={"status": 404})
        return PoolStats(error=f"HTTP {exc.code}")
    except urllib.error.URLError as exc:
        return PoolStats(error=f"Erro de rede: {exc.reason}")
    except json.JSONDecodeError as exc:
        return PoolStats(error=f"JSON inválido: {exc}")
    except Exception as exc:  # pragma: no cover - proteção defensiva
        return PoolStats(error=f"Erro inesperado: {exc}")

    if not isinstance(data, dict):
        return PoolStats(error="Resposta do pool em formato inesperado")

    return _normalize_pool(data, host)


def fetch_network_hashrate(url: str, timeout: float = 10.0) -> float:
    """Obtém o hashrate total da rede Ravencoin (em H/s).

    Compatível com o endpoint ``/api/stats`` do 2Miners (campo
    ``nodes[].networkhashps``) e com respostas genéricas que exponham
    ``networkHashrate``/``networkhashps``. Retorna 0.0 em caso de falha.
    """
    if not url:
        return 0.0
    try:
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return 0.0

    if not isinstance(data, dict):
        return 0.0

    nodes = data.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if isinstance(node, dict):
                value = node.get("networkhashps") or node.get("networkHashrate")
                if value is not None:
                    result = _to_float(value)
                    if result > 0:
                        return result

    for container in (data, data.get("stats") if isinstance(data.get("stats"), dict) else {}):
        for key in ("networkHashrate", "networkhashps", "network_hashrate", "network_hashrate_hs"):
            if key in container:
                result = _to_float(container.get(key))
                if result > 0:
                    return result
    return 0.0


class RPCError(Exception):
    """Erro retornado pelo nó Ravencoin ou falha de comunicação RPC."""


class RavencoinRPC:
    """Cliente JSON-RPC 1.0 mínimo para um nó Ravencoin local/remoto."""

    def __init__(self, url: str, user: str, password: str, timeout: float = 20.0) -> None:
        if url and not url.startswith(("http://", "https://")):
            url = "http://" + url
        self._url = url
        token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
        self._headers = {
            "Content-Type": "application/json",
            "Authorization": "Basic " + token,
            "Connection": "close",
        }
        self._timeout = timeout

    def call(self, method: str, params: Optional[List[Any]] = None) -> Any:
        """Executa uma chamada JSON-RPC e devolve o campo ``result``."""
        if not self._url:
            raise RPCError("URL do RPC não configurada")

        payload = {
            "jsonrpc": "1.0",
            "id": "rvn-miner-gui",
            "method": method,
            "params": params or [],
        }
        req = urllib.request.Request(
            self._url,
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers,
            method="POST",
        )

        try:
            # RPC de nó é normalmente local; não deve passar por proxy do ambiente.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=self._timeout) as resp:
                if getattr(resp, "status", 200) != 200:
                    raise RPCError(f"HTTP {resp.status}")
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            # O nó Ravencoin costuma devolver JSON com "error" mesmo em HTTP 500.
            try:
                err_json = json.loads(exc.read().decode("utf-8", "replace"))
                err = err_json.get("error") if isinstance(err_json, dict) else None
                if isinstance(err, dict):
                    msg = err.get("message") or str(err)
                elif err:
                    msg = str(err)
                else:
                    msg = f"HTTP {exc.code}"
            except Exception:
                msg = f"HTTP {exc.code}"
            raise RPCError(msg) from None
        except urllib.error.URLError as exc:
            raise RPCError(f"Erro de conexão: {exc.reason}") from None
        except json.JSONDecodeError as exc:
            raise RPCError(f"Resposta JSON inválida: {exc}") from None

        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise RPCError(f"Resposta JSON inválida: {exc}") from None

        if not isinstance(data, dict):
            raise RPCError("Resposta RPC em formato inesperado")
        if data.get("error") is not None:
            err = data["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise RPCError(msg)

        return data.get("result")

    def get_balance(self) -> float:
        """Retorna o saldo total da carteira do nó em RVN."""
        result = self.call("getbalance")
        return _to_float(result)

    def send_all(self, address: str, subtract_fee: bool = True) -> str:
        """Envia todo o saldo disponível para ``address`` e retorna o TXID."""
        balance = self.get_balance()
        if balance <= 0:
            raise RPCError("Saldo insuficiente")
        amount = round(balance, 8)
        txid = self.call("sendtoaddress", [address, amount, "", "", bool(subtract_fee)])
        if not txid:
            raise RPCError("O nó não retornou o TXID da transação")
        return str(txid)
