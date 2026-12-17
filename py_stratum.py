"""Cliente Stratum mínimo para pools de Ravencoin KawPow (ex.: 2Miners).

O protocolo implementado é o "Stratum" usado por pools como 2Miners e
kawpow-stratum-pool:

  * mining.subscribe  params: [agente]
        resposta: [session_id, extranonce_hex]
  * mining.authorize  params: [carteira.worker, senha]
  * mining.set_target params: [alvo_hex_256bits]
  * mining.set_difficulty / mining.set_extranonce (opcionais)
  * mining.notify     params: [job_id, header_hash, seed_hash, target,
                               clean_jobs, height, bits]
  * mining.submit     params: [carteira.worker, job_id, nonce_hex,
                               header_hash_hex, mix_hash_hex]
        onde nonce/header/mix vão prefixados com "0x" (o pool remove "0x").

O cliente também aceita o formato EthereumStratum/1.0.0 de 4 parâmetros em
mining.notify (job, seed, header, height), usando o alvo recebido via
mining.set_target/set_difficulty.
"""
from __future__ import annotations

import json
import queue
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any, Callable, Dict, List, Optional, Tuple

MASK32 = 0xFFFFFFFF
MASK64 = 0xFFFFFFFFFFFFFFFF
DIFF1_TARGET = 0x00000000FFFF0000000000000000000000000000000000000000000000000000


@dataclass
class StratumJob:
    job_id: str
    header_hex: str
    header_bytes: bytes
    seed_hex: str
    target_int: int
    clean_jobs: bool
    height: int
    bits: str
    epoch: int
    start_nonce: int
    target_hex: str = ""
    received_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "header_hex": self.header_hex,
            "header_bytes": self.header_bytes,
            "seed_hex": self.seed_hex,
            "target_int": self.target_int,
            "target_hex": self.target_hex,
            "clean_jobs": self.clean_jobs,
            "height": self.height,
            "bits": self.bits,
            "epoch": self.epoch,
            "start_nonce": self.start_nonce,
            "received_at": self.received_at,
        }


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes")
    return bool(value)


def _parse_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if not text:
        return 0
    try:
        if text.lower().startswith("0x"):
            return int(text, 16)
        if any(c in "abcdefABCDEF" for c in text):
            return int(text, 16)
        return int(text, 10)
    except ValueError:
        return 0


def normalize_hex32(value: str) -> str:
    text = (value or "").strip().lower()
    if text.startswith("0x"):
        text = text[2:]
    if len(text) != 64:
        raise ValueError("hash hexadecimal inválido (esperado 64 caracteres): %r" % (value,))
    bytes.fromhex(text)
    return text


def parse_extranonce(value: Any) -> int:
    """Converte o extranonce hexadecimal do pool no nonce inicial.

    O pool atribui um prefixo (ex.: "51"). O nonce de 8 bytes começa com esse
    prefixo nos bits mais significativos, como em kawpowminer.
    """
    text = str(value or "").strip()
    if text.lower().startswith("0x"):
        text = text[2:]
    if not text or len(text) % 2 != 0 or len(text) > 8:
        raise ValueError("extranonce inválido: %r" % (value,))
    int(text, 16)
    return int(text.ljust(16, "0"), 16)


def target_from_difficulty(difficulty: float) -> int:
    """Converte dificuldade Stratum em alvo de 256 bits (difficulty 1 = DIFF1)."""
    try:
        d = Fraction(Decimal(str(difficulty)))
    except (InvalidOperation, ValueError, ZeroDivisionError):
        return DIFF1_TARGET
    if d <= 0:
        return DIFF1_TARGET
    return int(Fraction(DIFF1_TARGET) / d)


def parse_notify(
    params: List[Any],
    *,
    current_target: int = DIFF1_TARGET,
    current_target_hex: str = "",
    extra_nonce: int = 0,
    epoch_length: int = 7500,
) -> StratumJob:
    """Interpreta os parâmetros de mining.notify e devolve StratumJob."""
    if not isinstance(params, list) or len(params) < 4:
        raise ValueError("mining.notify com parâmetros insuficientes")

    job_id = str(params[0])
    now = time.time()

    if len(params) >= 7:
        # Layout Stratum/2Miners/kawpow-stratum-pool.
        header_hex = normalize_hex32(str(params[1]))
        seed_hex = str(params[2]).strip().lower()
        target_hex = "0x" + str(params[3]).strip().lower().replace("0x", "")
        try:
            target_int = int(target_hex, 16)
        except ValueError:
            target_int = current_target
            target_hex = current_target_hex
        clean = _as_bool(params[4])
        height = _parse_int(params[5])
        bits = str(params[6])
    elif len(params) == 4:
        # Layout EthereumStratum/1.0.0: job, seed, header, height.
        seed_hex = str(params[1]).strip().lower()
        header_hex = normalize_hex32(str(params[2]))
        clean = False
        height = _parse_int(params[3])
        bits = ""
        target_int = current_target
        target_hex = current_target_hex or ("0x%064x" % current_target)
    else:
        raise ValueError("formato de mining.notify não suportado: %d parâmetros" % len(params))

    seed_hex = seed_hex[2:] if seed_hex.startswith("0x") else seed_hex
    epoch = height // int(epoch_length) if height >= 0 else 0

    return StratumJob(
        job_id=job_id,
        header_hex=header_hex,
        header_bytes=bytes.fromhex(header_hex),
        seed_hex=seed_hex,
        target_int=target_int,
        clean_jobs=clean,
        height=height,
        bits=bits,
        epoch=epoch,
        start_nonce=extra_nonce,
        target_hex=target_hex,
        received_at=now,
    )


def format_submit_params(
    user: str,
    job_id: str,
    nonce: int,
    header_hex: str,
    mix_hex: str,
) -> List[str]:
    """Monta os parâmetros de mining.submit no formato Stratum (com 0x)."""
    header = header_hex.strip().lower().replace("0x", "")
    mix = mix_hex.strip().lower().replace("0x", "")
    if len(header) != 64:
        raise ValueError("header_hash deve ter 64 caracteres hex")
    if len(mix) != 64:
        raise ValueError("mix_hash deve ter 64 caracteres hex")
    return [
        user,
        str(job_id),
        "0x%016x" % (int(nonce) & MASK64),
        "0x" + header,
        "0x" + mix,
    ]


class StratumClient:
    """Cliente Stratum com thread própria, reconexão e envio de shares."""

    def __init__(
        self,
        wallet: str,
        worker: str,
        host: str,
        port: int,
        password: str = "x",
        agent: str = "rvn-py-miner/0.1.0",
        use_ssl: bool = False,
        on_job: Optional[Callable[[StratumJob], None]] = None,
        on_share_result: Optional[Callable[[bool, Dict[str, Any], str], None]] = None,
        on_connected: Optional[Callable[[bool, str], None]] = None,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.wallet = wallet.strip()
        self.worker = worker.strip()
        self.user = self.wallet + ("." + self.worker if self.worker else "")
        self.host = host.strip()
        self.port = int(port)
        self.password = password if password is not None else "x"
        self.agent = agent
        self.use_ssl = bool(use_ssl)
        self.on_job = on_job
        self.on_share_result = on_share_result
        self.on_connected = on_connected
        self._log_cb = log

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._outgoing: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._sock: Optional[socket.socket] = None
        self._sock_lock = threading.Lock()
        self._id_lock = threading.Lock()
        self._next_id = 10
        self._pending_submits: Dict[int, Dict[str, Any]] = {}
        self._current_target = DIFF1_TARGET
        self._current_target_hex = "0x%064x" % DIFF1_TARGET
        self._extra_nonce = 0
        self._last_job: Optional[StratumJob] = None
        self._last_job_lock = threading.Lock()
        self.connected = False
        self.authorized = False
        self.reconnect_delay = 5.0

    # ---------------------------------------------------------------- logging
    def _log(self, message: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(message)
            except Exception:
                pass

    def _new_id(self) -> int:
        with self._id_lock:
            value = self._next_id
            self._next_id += 1
            return value

    # ------------------------------------------------------------- public API
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="stratum", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._close_socket()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self._thread = None

    def submit_share(
        self,
        job_id: str,
        header_hex: str,
        nonce: int,
        mix_hex: str,
    ) -> None:
        self._outgoing.put(
            {
                "job_id": str(job_id),
                "header_hex": header_hex,
                "nonce": int(nonce),
                "mix_hex": mix_hex,
                "submitted_at": time.time(),
            }
        )

    # -------------------------------------------------------------- internals
    def _close_socket(self) -> None:
        with self._sock_lock:
            sock = self._sock
            self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    def _emit_connected(self, ok: bool, reason: str = "") -> None:
        self.connected = ok
        if self.on_connected is not None:
            try:
                self.on_connected(ok, reason)
            except Exception:
                pass

    def _send_json(self, sock: socket.socket, obj: Dict[str, Any]) -> None:
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")
        sock.sendall(data)

    def _run(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                self._session()
                backoff = 1.0
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._log("stratum: desconectado (%s); reconectando em %.0fs" % (exc, backoff))
            finally:
                self.authorized = False
                self._emit_connected(False, "desconectado")
                self._close_socket()
                try:
                    while True:
                        self._outgoing.get_nowait()
                except queue.Empty:
                    pass
                self._pending_submits.clear()
            if self._stop_event.wait(backoff):
                break
            backoff = min(30.0, backoff * 1.6)

    def _handle_line(self, sock: socket.socket, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            self._log("stratum: mensagem inválida recebida")
            return
        if not isinstance(msg, dict):
            return

        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params")

        if method == "mining.notify":
            self._handle_notify(params if isinstance(params, list) else [])
            return
        if method == "mining.set_target":
            self._handle_set_target(params if isinstance(params, list) else [])
            return
        if method == "mining.set_difficulty":
            self._handle_set_difficulty(params if isinstance(params, list) else [])
            return
        if method == "mining.set_extranonce":
            self._handle_set_extranonce(params if isinstance(params, list) else [])
            return
        if method in ("mining.bye", "client.reconnect"):
            self._log("stratum: pool solicitou reconexão (%s)" % method)
            raise ConnectionError("pool solicitou reconexão")
        if method == "client.get_version":
            try:
                self._send_json(
                    sock,
                    {"id": msg_id, "result": self.agent, "error": None, "jsonrpc": "2.0"},
                )
            except Exception:
                pass
            return
        if method is not None:
            # Notificação desconhecida: ignora.
            return

        if msg_id == 1:
            if msg.get("error"):
                raise RuntimeError("mining.subscribe recusado: %r" % (msg.get("error"),))
            result = msg.get("result")
            enonce: Any = None
            if isinstance(result, list):
                if len(result) >= 2 and isinstance(result[1], str):
                    enonce = result[1]
                elif result and isinstance(result[0], str):
                    enonce = result[0]
                elif result and isinstance(result[0], list):
                    # Alguns pools aninham a assinatura; procura string hex.
                    for item in result:
                        if isinstance(item, str):
                            enonce = item
                            break
            if enonce:
                try:
                    self._extra_nonce = parse_extranonce(enonce)
                    self._log("stratum: extranonce=%s (nonce inicial 0x%016x)" % (enonce, self._extra_nonce))
                except ValueError as exc:
                    self._log("stratum: %s" % exc)
            self._send_json(
                sock,
                {
                    "id": 3,
                    "method": "mining.authorize",
                    "params": [self.user, self.password],
                    "jsonrpc": "2.0",
                },
            )
            return

        if msg_id == 3:
            if msg.get("error") or not msg.get("result"):
                raise RuntimeError(
                    "mining.authorize recusado: %r" % (msg.get("error") or msg.get("result"),)
                )
            self.authorized = True
            self._emit_connected(True, "autorizado")
            self._log("stratum: conectado e autorizado em %s:%d" % (self.host, self.port))
            return

        # Resposta de mining.submit.
        if isinstance(msg_id, int):
            info = self._pending_submits.pop(msg_id, None)
            if info is None:
                return
            error = msg.get("error")
            ok = (not error) and bool(msg.get("result"))
            reason = ""
            if error:
                reason = str(error)
            elif not msg.get("result"):
                reason = "share rejeitado pelo pool"
            if self.on_share_result is not None:
                try:
                    self.on_share_result(ok, info, reason)
                except Exception:
                    pass

    def _handle_notify(self, params: List[Any]) -> None:
        try:
            job = parse_notify(
                params,
                current_target=self._current_target,
                current_target_hex=self._current_target_hex,
                extra_nonce=self._extra_nonce,
            )
        except Exception as exc:
            self._log("stratum: mining.notify inválido: %s" % exc)
            return
        with self._last_job_lock:
            self._last_job = job
        if self.on_job is not None:
            try:
                self.on_job(job)
            except Exception as exc:
                self._log("stratum: erro ao processar job: %s" % exc)

    def _handle_set_target(self, params: List[Any]) -> None:
        if not params:
            return
        text = str(params[0]).strip().lower().replace("0x", "")
        try:
            target_int = int(text, 16)
        except ValueError:
            return
        if target_int <= 0:
            return
        self._current_target = target_int
        self._current_target_hex = "0x" + text.rjust(64, "0")
        # Atualiza o job atual, se existir.
        with self._last_job_lock:
            job = self._last_job
            if job is not None:
                job.target_int = target_int
                job.target_hex = self._current_target_hex
        if job is not None and self.on_job is not None:
            try:
                self.on_job(job)
            except Exception:
                pass

    def _handle_set_difficulty(self, params: List[Any]) -> None:
        if not params:
            return
        try:
            diff = float(params[0])
        except (TypeError, ValueError):
            return
        target_int = target_from_difficulty(diff)
        self._current_target = target_int
        self._current_target_hex = "0x%064x" % target_int
        with self._last_job_lock:
            job = self._last_job
            if job is not None:
                job.target_int = target_int
                job.target_hex = self._current_target_hex
        if job is not None and self.on_job is not None:
            try:
                self.on_job(job)
            except Exception:
                pass

    def _handle_set_extranonce(self, params: List[Any]) -> None:
        if not params:
            return
        try:
            value = parse_extranonce(params[0])
            self._extra_nonce = value
            self._log("stratum: novo extranonce=%s (nonce inicial 0x%016x)" % (params[0], value))
        except ValueError as exc:
            self._log("stratum: %s" % exc)
            return
        with self._last_job_lock:
            job = self._last_job
            if job is not None:
                job.start_nonce = value
        if job is not None and self.on_job is not None:
            try:
                self.on_job(job)
            except Exception:
                pass

    def _flush_outgoing(self, sock: socket.socket) -> None:
        while True:
            try:
                item = self._outgoing.get_nowait()
            except queue.Empty:
                return
            try:
                params = format_submit_params(
                    self.user,
                    item["job_id"],
                    item["nonce"],
                    item["header_hex"],
                    item["mix_hex"],
                )
            except Exception as exc:
                self._log("stratum: share inválido não enviado: %s" % exc)
                if self.on_share_result is not None:
                    try:
                        self.on_share_result(False, item, str(exc))
                    except Exception:
                        pass
                continue
            msg_id = self._new_id()
            self._pending_submits[msg_id] = item
            payload = {
                "id": msg_id,
                "method": "mining.submit",
                "params": params,
                "jsonrpc": "2.0",
            }
            try:
                self._send_json(sock, payload)
            except Exception:
                # Recoloca na fila para a próxima conexão? Share antigo tende a
                # ser rejeitado; informa como rejeitado para não travar.
                self._pending_submits.pop(msg_id, None)
                if self.on_share_result is not None:
                    try:
                        self.on_share_result(False, item, "falha ao enviar share")
                    except Exception:
                        pass

    def _session(self) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=10.0)
        if self.use_ssl:
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(sock, server_hostname=self.host)
        sock.settimeout(0.2)
        with self._sock_lock:
            self._sock = sock
        self._emit_connected(False, "conectando")
        self._log("stratum: conectando a %s:%d ..." % (self.host, self.port))
        self._send_json(
            sock,
            {
                "id": 1,
                "method": "mining.subscribe",
                "params": [self.agent],
                "jsonrpc": "2.0",
            },
        )
        buffer = b""
        last_ping = time.time()
        while not self._stop_event.is_set():
            try:
                chunk = sock.recv(65536)
                if not chunk:
                    raise ConnectionError("conexão encerrada pelo pool")
                buffer += chunk
                while b"\n" in buffer:
                    raw_line, buffer = buffer.split(b"\n", 1)
                    self._handle_line(sock, raw_line.decode("utf-8", "replace"))
            except socket.timeout:
                pass
            except ssl.SSLWantReadError:
                pass

            self._flush_outgoing(sock)

            # Limpa submissões muito antigas (sem resposta) para não vazar memória.
            now = time.time()
            if now - last_ping > 60.0:
                last_ping = now
                stale = [k for k, v in self._pending_submits.items() if now - v.get("submitted_at", now) > 300.0]
                for k in stale:
                    info = self._pending_submits.pop(k, None)
                    if info is not None and self.on_share_result is not None:
                        try:
                            self.on_share_result(False, info, "tempo esgotado aguardando resposta")
                        except Exception:
                            pass
