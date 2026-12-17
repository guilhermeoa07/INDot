"""Ravencoin Miner GUI — orquestrador de mineração KawPow.

Este aplicativo inicia um minerador como subprocesso (T-Rex, lolMiner,
SRBMiner-MULTI, TeamRedMiner ou o modo didático em Python puro), consulta a
API HTTP local do minerador e a API do pool, e exibe hashrate, shares, saldo e
estimativa de ganhos em uma interface Tkinter.

O modo "python" executa python_miner.py (KawPow 100% em Python, em memória
compartilhada por vários processos) com limite de CPU configurável, teto de
90% dos núcleos lógicos e teto de 90% da memória. Ele é educacional e produz
hashrate muito baixo.

O botão "Transferir para carteira" só movimenta fundos quando o RPC de um nó
Ravencoin está habilitado; caso contrário, explica que o pool paga diretamente
para a carteira configurada.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

from miner_adapters import (
    MinerAdapter,
    MinerStats,
    fetch_miner_stats,
    get_adapter,
    request_python_stop,
)
from rvn_address import is_valid_rvn_address
from wallet_services import (
    PoolStats,
    RavencoinRPC,
    RPCError,
    fetch_network_hashrate,
    fetch_pool_stats,
)

DEFAULT_CONFIG: Dict[str, Any] = {
    "wallet": "RQ68mmPT5ZidMo92RcugrvCmWtmTw9j5Kx",
    "worker": "rig1",
    "pool_host": "rvn.2miners.com",
    "pool_port": 6060,
    "pool_password": "x",
    "miner_type": "t-rex",
    "miner_path": "t-rex",
    "api_host": "127.0.0.1",
    "api_port": 4067,
    "pool_stats_url": "https://rvn.2miners.com/api/accounts/{wallet}",
    "network_stats_url": "https://rvn.2miners.com/api/stats",
    "refresh_seconds": 5,
    "rpc_enabled": False,
    "rpc_url": "http://127.0.0.1:8766",
    "rpc_user": "rpcuser",
    "rpc_password": "rpcpassword",
    "extra_args": ["--temperature-limit", "80", "--temperature-start", "70"],
    "python_cpu_limit_percent": 90,
}

MINER_TYPES = ["t-rex", "lolminer", "srbminer", "teamredminer", "python", "demo"]
APP_TITLE = "Ravencoin Miner GUI — KawPow"
MIN_WIDTH, MIN_HEIGHT = 940, 680


def get_config_path() -> Path:
    """Retorna o caminho de config.json (compatível com PyInstaller)."""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent
    return base / "config.json"


def load_config() -> Dict[str, Any]:
    """Carrega config.json, aplicando padrões e preservando chaves extras."""
    cfg = dict(DEFAULT_CONFIG)
    path = get_config_path()
    if path.is_file():
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    """Salva config.json de forma atômica."""
    path = get_config_path()
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, ensure_ascii=False)
    os.replace(str(tmp), str(path))


def fmt_hashrate(value: float) -> str:
    """Formata hashrate em H/s, kH/s, MH/s, GH/s ou TH/s."""
    if value <= 0:
        return "0 H/s"
    units = ["H/s", "kH/s", "MH/s", "GH/s", "TH/s"]
    idx = 0
    while value >= 1000.0 and idx < len(units) - 1:
        value /= 1000.0
        idx += 1
    return f"{value:.2f} {units[idx]}"


def fmt_uptime(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def fmt_rvn(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value:.4f} RVN"


class MinerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.minsize(MIN_WIDTH, MIN_HEIGHT)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.cfg: Dict[str, Any] = load_config()
        self.proc: Optional[subprocess.Popen] = None
        self.running: bool = False
        self.stop_event = threading.Event()
        self.msg_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self.reader_thread: Optional[threading.Thread] = None
        self.poller_thread: Optional[threading.Thread] = None
        self.start_time: Optional[float] = None
        self.run_id: int = 0
        self.current_hashrate: float = 0.0
        self.network_hashrate: float = 0.0
        self.pool_stats: Optional[PoolStats] = None
        self.transfer_busy: bool = False
        self.active_miner_type: str = ""

        self._build_ui()
        self._load_config_to_ui()
        self.after(200, self._drain_queue)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        cfg_frame = ttk.LabelFrame(self, text="Configuração", padding=10)
        cfg_frame.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 5))
        for col in range(8):
            cfg_frame.columnconfigure(col, weight=1 if col % 2 == 1 else 0)

        def add_label(parent: tk.Widget, text: str, row: int, col: int) -> None:
            ttk.Label(parent, text=text).grid(row=row, column=col, sticky="w", padx=5, pady=3)

        add_label(cfg_frame, "Carteira RVN:", 0, 0)
        self.e_wallet = ttk.Entry(cfg_frame)
        self.e_wallet.grid(row=0, column=1, columnspan=3, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "Worker:", 0, 4)
        self.e_worker = ttk.Entry(cfg_frame, width=16)
        self.e_worker.grid(row=0, column=5, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "Pool host:", 1, 0)
        self.e_pool_host = ttk.Entry(cfg_frame)
        self.e_pool_host.grid(row=1, column=1, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "Pool port:", 1, 2)
        self.e_pool_port = ttk.Entry(cfg_frame, width=10)
        self.e_pool_port.grid(row=1, column=3, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "Senha pool:", 1, 4)
        self.e_pool_pass = ttk.Entry(cfg_frame, width=16, show="*")
        self.e_pool_pass.grid(row=1, column=5, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "Minerador:", 2, 0)
        self.cb_miner = ttk.Combobox(
            cfg_frame, values=MINER_TYPES, state="readonly", width=18
        )
        self.cb_miner.grid(row=2, column=1, sticky="ew", padx=5, pady=3)
        self.cb_miner.bind("<<ComboboxSelected>>", self._on_miner_change)

        add_label(cfg_frame, "Caminho executável:", 2, 2)
        self.e_miner_path = ttk.Entry(cfg_frame)
        self.e_miner_path.grid(row=2, column=3, columnspan=3, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "API host:", 3, 0)
        self.e_api_host = ttk.Entry(cfg_frame, width=18)
        self.e_api_host.grid(row=3, column=1, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "API port:", 3, 2)
        self.e_api_port = ttk.Entry(cfg_frame, width=10)
        self.e_api_port.grid(row=3, column=3, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "URL stats pool:", 3, 4)
        self.e_pool_stats_url = ttk.Entry(cfg_frame)
        self.e_pool_stats_url.grid(row=3, column=5, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "Atualizar a cada (s):", 4, 0)
        self.e_refresh = ttk.Entry(cfg_frame, width=10)
        self.e_refresh.grid(row=4, column=1, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "Extra args (JSON):", 4, 2)
        self.e_extra_args = ttk.Entry(cfg_frame)
        self.e_extra_args.grid(row=4, column=3, columnspan=3, sticky="ew", padx=5, pady=3)

        self.var_rpc_enabled = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            cfg_frame, text="Habilitar RPC do nó Ravencoin", variable=self.var_rpc_enabled
        ).grid(row=5, column=0, columnspan=2, sticky="w", padx=5, pady=3)

        add_label(cfg_frame, "RPC URL:", 5, 2)
        self.e_rpc_url = ttk.Entry(cfg_frame)
        self.e_rpc_url.grid(row=5, column=3, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "RPC user:", 5, 4)
        self.e_rpc_user = ttk.Entry(cfg_frame, width=16)
        self.e_rpc_user.grid(row=5, column=5, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "RPC password:", 6, 2)
        self.e_rpc_pass = ttk.Entry(cfg_frame, width=22, show="*")
        self.e_rpc_pass.grid(row=6, column=3, sticky="ew", padx=5, pady=3)

        add_label(cfg_frame, "Limite CPU (%):", 6, 4)
        self.e_cpu_limit = ttk.Entry(cfg_frame, width=16)
        self.e_cpu_limit.grid(row=6, column=5, sticky="ew", padx=5, pady=3)

        btn_frame = ttk.Frame(cfg_frame)
        btn_frame.grid(row=7, column=0, columnspan=6, pady=(8, 2), sticky="w")
        ttk.Button(btn_frame, text="Salvar configuração", command=self._on_save_clicked).pack(
            side="left", padx=4
        )
        self.btn_start = ttk.Button(btn_frame, text="Iniciar mineração", command=self.start_mining)
        self.btn_start.pack(side="left", padx=4)
        self.btn_stop = ttk.Button(btn_frame, text="Parar", command=self.stop_mining)
        self.btn_stop.pack(side="left", padx=4)
        self.btn_transfer = ttk.Button(
            btn_frame, text="Transferir para carteira", command=self.transfer_to_wallet
        )
        self.btn_transfer.pack(side="left", padx=4)
        ttk.Button(btn_frame, text="Abrir painel do pool", command=self.open_pool_dashboard).pack(
            side="left", padx=4
        )

        # Painel de estatísticas
        stats_frame = ttk.LabelFrame(self, text="Estatísticas", padding=10)
        stats_frame.grid(row=1, column=0, sticky="ew", padx=10, pady=5)
        for col in (1, 3, 5):
            stats_frame.columnconfigure(col, weight=1)

        self.lbl_status = self._stat_label(stats_frame, "Status:", 0, 0, "Parado")
        self.lbl_hashrate = self._stat_label(stats_frame, "Hashrate:", 0, 2, "0 H/s")
        self.lbl_accepted = self._stat_label(stats_frame, "Shares aceitos:", 0, 4, "0")
        self.lbl_rejected = self._stat_label(stats_frame, "Shares rejeitados:", 1, 0, "0")
        self.lbl_uptime = self._stat_label(stats_frame, "Uptime:", 1, 2, "00:00:00")
        self.lbl_pool_balance = self._stat_label(stats_frame, "Saldo no pool:", 1, 4, "—")
        self.lbl_total_paid = self._stat_label(stats_frame, "Total pago:", 2, 0, "—")
        self.lbl_workers = self._stat_label(stats_frame, "Workers:", 2, 2, "0")
        self.lbl_est_day = self._stat_label(stats_frame, "Estimativa RVN/dia:", 2, 4, "—")

        # Log
        log_frame = ttk.LabelFrame(self, text="Log", padding=5)
        log_frame.grid(row=2, column=0, sticky="nsew", padx=10, pady=5)
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.log_text = scrolledtext.ScrolledText(
            log_frame, state="disabled", height=12, font=("Consolas", 9), wrap="word"
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")

        self.status_var = tk.StringVar(value="Pronto")
        ttk.Label(self, textvariable=self.status_var, relief="sunken", anchor="w", padding=5).grid(
            row=3, column=0, sticky="ew", padx=10, pady=(0, 10)
        )

    @staticmethod
    def _stat_label(
        parent: tk.Widget, text: str, row: int, col: int, default: str
    ) -> ttk.Label:
        ttk.Label(parent, text=text, font=("TkDefaultFont", 9, "bold")).grid(
            row=row, column=col, sticky="w", padx=5, pady=2
        )
        lbl = ttk.Label(parent, text=default, font=("TkDefaultFont", 9))
        lbl.grid(row=row, column=col + 1, sticky="w", padx=5, pady=2)
        return lbl

    def _load_config_to_ui(self) -> None:
        def set_entry(widget: ttk.Entry, value: Any) -> None:
            widget.delete(0, tk.END)
            widget.insert(0, "" if value is None else str(value))

        set_entry(self.e_wallet, self.cfg.get("wallet", ""))
        set_entry(self.e_worker, self.cfg.get("worker", ""))
        set_entry(self.e_pool_host, self.cfg.get("pool_host", ""))
        set_entry(self.e_pool_port, self.cfg.get("pool_port", ""))
        set_entry(self.e_pool_pass, self.cfg.get("pool_password", ""))
        self.cb_miner.set(self.cfg.get("miner_type", "t-rex"))
        set_entry(self.e_miner_path, self.cfg.get("miner_path", ""))
        set_entry(self.e_api_host, self.cfg.get("api_host", "127.0.0.1"))
        set_entry(self.e_api_port, self.cfg.get("api_port", 4067))
        set_entry(self.e_pool_stats_url, self.cfg.get("pool_stats_url", ""))
        set_entry(self.e_refresh, self.cfg.get("refresh_seconds", 5))
        set_entry(
            self.e_extra_args,
            json.dumps(self.cfg.get("extra_args", []), ensure_ascii=False),
        )
        self.var_rpc_enabled.set(bool(self.cfg.get("rpc_enabled", False)))
        set_entry(self.e_rpc_url, self.cfg.get("rpc_url", ""))
        set_entry(self.e_rpc_user, self.cfg.get("rpc_user", ""))
        set_entry(self.e_rpc_pass, self.cfg.get("rpc_password", ""))
        set_entry(self.e_cpu_limit, self.cfg.get("python_cpu_limit_percent", 90))
        self._on_miner_change()

    def _on_miner_change(self, event: Any = None) -> None:
        if self.cb_miner.get() in ("demo", "python"):
            self.e_miner_path.config(state="disabled")
        else:
            self.e_miner_path.config(state="normal")

    # ------------------------------------------------------- Config helpers
    def _collect_config_from_ui(self, show_errors: bool = True) -> Optional[Dict[str, Any]]:
        """Valida os campos da UI e devolve um dict de configuração ou None."""

        def fail(message: str) -> Optional[Dict[str, Any]]:
            if show_errors:
                messagebox.showerror("Erro de validação", message)
            return None

        wallet = self.e_wallet.get().strip()
        if not is_valid_rvn_address(wallet):
            return fail("Endereço RVN inválido.")

        pool_host = self.e_pool_host.get().strip()
        if not pool_host:
            return fail("Pool host é obrigatório.")

        try:
            pool_port = int(self.e_pool_port.get().strip())
            if not 1 <= pool_port <= 65535:
                raise ValueError
        except ValueError:
            return fail("Porta do pool inválida (use 1–65535).")

        miner_type = self.cb_miner.get().strip()
        if miner_type not in MINER_TYPES:
            return fail("Tipo de minerador inválido.")

        miner_path = self.e_miner_path.get().strip()
        if miner_type not in ("demo", "python") and not miner_path:
            return fail("Informe o caminho do executável do minerador.")

        api_host = self.e_api_host.get().strip() or "127.0.0.1"
        try:
            api_port = int(self.e_api_port.get().strip())
            if not 1 <= api_port <= 65535:
                raise ValueError
        except ValueError:
            return fail("Porta da API inválida (use 1–65535).")

        try:
            refresh = int(self.e_refresh.get().strip())
            if not 1 <= refresh <= 3600:
                raise ValueError
        except ValueError:
            return fail("Intervalo de atualização inválido (use 1–3600 s).")

        try:
            cpu_limit = float(self.e_cpu_limit.get().strip())
            if not 5.0 <= cpu_limit <= 90.0:
                raise ValueError
        except ValueError:
            return fail("Limite de CPU inválido (use 5–90%; o teto do modo Python é 90%).")

        try:
            extra = json.loads(self.e_extra_args.get().strip() or "[]")
            if not isinstance(extra, list) or not all(isinstance(x, str) for x in extra):
                raise ValueError
        except Exception:
            return fail('Extra args deve ser uma lista JSON de strings (ex.: ["--intensity", "20"]).')

        cfg = dict(self.cfg)
        cfg.update(
            {
                "wallet": wallet,
                "worker": self.e_worker.get().strip(),
                "pool_host": pool_host,
                "pool_port": pool_port,
                "pool_password": self.e_pool_pass.get(),
                "miner_type": miner_type,
                "miner_path": miner_path,
                "api_host": api_host,
                "api_port": api_port,
                "pool_stats_url": self.e_pool_stats_url.get().strip(),
                "refresh_seconds": refresh,
                "rpc_enabled": bool(self.var_rpc_enabled.get()),
                "rpc_url": self.e_rpc_url.get().strip(),
                "rpc_user": self.e_rpc_user.get().strip(),
                "rpc_password": self.e_rpc_pass.get(),
                "extra_args": extra,
                "python_cpu_limit_percent": cpu_limit,
            }
        )
        return cfg

    def _on_save_clicked(self) -> None:
        cfg = self._collect_config_from_ui(show_errors=True)
        if cfg is None:
            return
        try:
            save_config(cfg)
            self.cfg = cfg
            self._log("Configuração salva com sucesso.")
            messagebox.showinfo("Sucesso", "Configuração salva.")
        except Exception as exc:
            self._log(f"Erro ao salvar configuração: {exc}")
            messagebox.showerror("Erro", f"Falha ao salvar configuração:\n{exc}")

    # ------------------------------------------------------------- Logging
    def _log(self, message: str) -> None:
        self.msg_queue.put(("log", f"[{datetime.now().strftime('%H:%M:%S')}] {message}"))

    def _append_log_ui(self, message: str) -> None:
        self.log_text.config(state="normal")
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.see(tk.END)
        self.log_text.config(state="disabled")

    def _set_status(self, text: str) -> None:
        self.status_var.set(text)
        self.lbl_status.config(text=text)

    # ------------------------------------------------------------- Start/Stop
    def start_mining(self) -> None:
        if self.running:
            messagebox.showwarning("Aviso", "A mineração já está em execução.")
            return

        cfg = self._collect_config_from_ui(show_errors=True)
        if cfg is None:
            return
        try:
            save_config(cfg)
        except Exception as exc:
            self._log(f"Aviso: não foi possível salvar config.json: {exc}")
        self.cfg = cfg

        miner_type = cfg["miner_type"]
        adapter = get_adapter(miner_type)
        # Cada execução recebe seu próprio Event para evitar corrida com uma
        # thread de polling antiga que ainda esteja bloqueada em uma requisição.
        self.stop_event = threading.Event()
        run_stop_event = self.stop_event
        self.start_time = time.time()
        self.current_hashrate = 0.0
        self.network_hashrate = 0.0
        self.pool_stats = None
        self.running = True
        self.active_miner_type = miner_type
        self.run_id += 1
        run_id = self.run_id
        self._update_stats_labels(reset=True)

        if miner_type == "demo":
            self._log("Modo DEMO iniciado (sem subprocesso; estatísticas simuladas).")
        elif miner_type == "python":
            cpu_limit = float(cfg.get("python_cpu_limit_percent", 90))
            self._log(
                "Modo Python (didático): KawPow em Python puro, com hashrate muito baixo "
                "e shares raríssimos; limite de CPU %.0f%% (teto de 90%% dos núcleos/da memória)."
                % cpu_limit
            )
            self._log(
                "Dica: instale pycryptodome (pip install pycryptodome) para acelerar o Keccak; "
                "o primeiro início gera o cache leve da época e pode demorar."
            )
            try:
                cmd = adapter.build_command(cfg)
                self._log("Iniciando minerador Python: " + " ".join(cmd))
                kwargs: Dict[str, Any] = {
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "bufsize": 1,
                }
                if sys.platform == "win32":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                else:
                    kwargs["start_new_session"] = True
                self.proc = subprocess.Popen(cmd, **kwargs)
            except Exception as exc:
                self.running = False
                self.start_time = None
                self.active_miner_type = ""
                self._log(f"Falha ao iniciar minerador Python: {exc}")
                messagebox.showerror("Erro", f"Não foi possível iniciar o minerador Python:\n{exc}")
                self._set_status("Parado")
                return
            self.reader_thread = threading.Thread(
                target=self._reader_loop, args=(self.proc, run_id), daemon=True
            )
            self.reader_thread.start()
        else:
            try:
                cmd = adapter.build_command(cfg)
                self._log("Iniciando minerador: " + " ".join(cmd))
                kwargs: Dict[str, Any] = {
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "bufsize": 1,
                }
                if sys.platform == "win32":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                else:
                    kwargs["start_new_session"] = True
                self.proc = subprocess.Popen(cmd, **kwargs)
            except Exception as exc:
                self.running = False
                self.start_time = None
                self._log(f"Falha ao iniciar minerador: {exc}")
                messagebox.showerror("Erro", f"Não foi possível iniciar o minerador:\n{exc}")
                self._set_status("Parado")
                return

            self.reader_thread = threading.Thread(
                target=self._reader_loop, args=(self.proc, run_id), daemon=True
            )
            self.reader_thread.start()

        self.poller_thread = threading.Thread(
            target=self._poller_loop,
            args=(adapter, cfg, run_id, run_stop_event),
            daemon=True,
        )
        self.poller_thread.start()
        if miner_type == "demo":
            self._set_status("Rodando (DEMO)")
        elif miner_type == "python":
            self._set_status("Iniciando Python didático...")
        else:
            self._set_status("Rodando")

    def stop_mining(self) -> None:
        if not self.running and self.proc is None:
            return

        self._log("Parando mineração...")
        self.running = False
        self.stop_event.set()
        proc = self.proc
        self.proc = None

        if proc is not None:
            try:
                if self.active_miner_type == "python":
                    # Encerramento limpo: o minerador Python para os workers,
                    # fecha a memória compartilhada e remove o cache da RAM.
                    if request_python_stop(self.cfg, timeout=2.0):
                        try:
                            proc.wait(timeout=4)
                        except subprocess.TimeoutExpired:
                            pass
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        if sys.platform == "win32":
                            try:
                                subprocess.run(
                                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    timeout=5,
                                )
                            except Exception:
                                pass
                        else:
                            proc.kill()
                        try:
                            proc.wait(timeout=5)
                        except Exception:
                            pass
            except Exception as exc:
                self._log(f"Erro ao encerrar processo do minerador: {exc}")

        if self.reader_thread is not None and self.reader_thread.is_alive():
            self.reader_thread.join(timeout=2)
        if self.poller_thread is not None and self.poller_thread.is_alive():
            self.poller_thread.join(timeout=2)
        self.reader_thread = None
        self.poller_thread = None

        self.running = False
        self.active_miner_type = ""
        self.start_time = None
        self.lbl_uptime.config(text="00:00:00")
        self._set_status("Parado")
        self._log("Mineração parada.")

    # ------------------------------------------------------------- Threads
    def _reader_loop(self, proc: subprocess.Popen, run_id: int) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    line = line.rstrip()
                    if line:
                        self.msg_queue.put(("miner_line", line))
        finally:
            code = proc.poll()
            if code is None:
                try:
                    code = proc.wait(timeout=2)
                except Exception:
                    code = -1
            self.msg_queue.put(("miner_exit", (run_id, code)))

    def _poller_loop(
        self,
        adapter: MinerAdapter,
        cfg: Dict[str, Any],
        run_id: int,
        stop_event: threading.Event,
    ) -> None:
        refresh = max(1, int(cfg.get("refresh_seconds", 5)))
        last_miner_error = ""
        last_pool_error = ""
        last_network_fetch = 0.0

        while not stop_event.is_set():
            # Estatísticas do minerador local
            try:
                stats = fetch_miner_stats(adapter, cfg, timeout=min(5.0, float(refresh)))
                self.msg_queue.put(("miner_stats", (run_id, stats)))
                last_miner_error = ""
            except Exception as exc:
                error = str(exc)
                if error != last_miner_error:
                    self.msg_queue.put(("miner_stats_error", (run_id, error)))
                    last_miner_error = error

            # Estatísticas do pool
            stats_url = str(cfg.get("pool_stats_url", "")).strip()
            if stats_url:
                pool_stats = fetch_pool_stats(stats_url, cfg["wallet"], timeout=10.0)
                self.msg_queue.put(("pool_stats", (run_id, pool_stats)))
                if pool_stats.error and pool_stats.error != last_pool_error:
                    self.msg_queue.put(("pool_error", (run_id, pool_stats.error)))
                    last_pool_error = pool_stats.error
                elif not pool_stats.error:
                    last_pool_error = ""

            # Hashrate da rede (para estimativa), atualizado a cada 60 s
            now = time.time()
            network_url = str(cfg.get("network_stats_url", "")).strip()
            if network_url and now - last_network_fetch >= 60.0:
                last_network_fetch = now
                network_hashrate = fetch_network_hashrate(network_url, timeout=10.0)
                if network_hashrate > 0:
                    self.msg_queue.put(("network_hashrate", (run_id, network_hashrate)))

            stop_event.wait(refresh)

    # --------------------------------------------------------- Queue/UI loop
    def _drain_queue(self) -> None:
        try:
            while True:
                kind, payload = self.msg_queue.get_nowait()
                if kind == "log":
                    self._append_log_ui(payload)
                elif kind == "miner_line":
                    self._handle_miner_line(payload)
                elif kind == "miner_exit":
                    run_id, code = payload
                    self._handle_miner_exit(run_id, int(code))
                elif kind == "miner_stats":
                    run_id, stats = payload
                    if run_id == self.run_id:
                        self._handle_miner_stats(stats)
                elif kind == "miner_stats_error":
                    run_id, _error = payload
                    if run_id == self.run_id and self.running:
                        self.lbl_hashrate.config(text="offline")
                elif kind == "pool_stats":
                    run_id, pool_stats = payload
                    if run_id == self.run_id:
                        self._handle_pool_stats(pool_stats)
                elif kind == "pool_error":
                    run_id, error = payload
                    if run_id == self.run_id:
                        self._log(f"Erro no pool: {error}")
                elif kind == "network_hashrate":
                    run_id, value = payload
                    if run_id == self.run_id:
                        self.network_hashrate = value
                        self._update_estimate()
                elif kind == "rpc_balance":
                    self._ask_transfer_confirmation(payload)
                elif kind == "rpc_ok":
                    self.transfer_busy = False
                    self.btn_transfer.config(state="normal")
                    self._log(f"Transferência enviada. TXID: {payload}")
                    messagebox.showinfo("Transferência enviada", f"TXID:\n{payload}")
                elif kind == "rpc_err":
                    self.transfer_busy = False
                    self.btn_transfer.config(state="normal")
                    self._log(f"Erro na transferência: {payload}")
                    messagebox.showerror("Erro RPC", f"Falha na transferência:\n{payload}")
        except queue.Empty:
            pass

        if self.start_time is not None and self.running:
            self.lbl_uptime.config(text=fmt_uptime(int(time.time() - self.start_time)))
        self.after(200, self._drain_queue)

    def _handle_miner_line(self, line: str) -> None:
        lowered = line.lower()
        interesting = (
            "accepted", "rejected", "hashrate", "error", "share", "gpu", "connected",
            "stratum", "cache", "keccak", "workers", "mineração", "job:", "época", "erro",
            "limite de cpu",
        )
        if any(key in lowered for key in interesting):
            self._append_log_ui(f"[miner] {line}")

    def _handle_miner_exit(self, run_id: int, code: int) -> None:
        if run_id != self.run_id or not self.running:
            return
        self._log(f"Minerador finalizou inesperadamente (código {code}).")
        self.stop_event.set()
        self.running = False
        self.proc = None
        self.start_time = None
        self._set_status(f"Parado (código {code})")

    def _handle_miner_stats(self, stats: MinerStats) -> None:
        self.current_hashrate = stats.hashrate_hs
        self.lbl_hashrate.config(text=fmt_hashrate(stats.hashrate_hs))
        self.lbl_accepted.config(text=str(stats.accepted))
        self.lbl_rejected.config(text=str(stats.rejected))
        if stats.uptime_s > 0:
            self.lbl_uptime.config(text=fmt_uptime(stats.uptime_s))
        if self.active_miner_type == "python":
            raw = stats.raw or {}
            state = str(raw.get("status", ""))
            if state == "building_cache":
                pct = float(raw.get("cache_progress", 0.0) or 0.0)
                self._set_status(f"Preparando cache da época ({pct:.0f}%)")
            elif state == "mining":
                self._set_status(
                    "Rodando (Python didático) — CPU %.0f%% | RAM %.0f MB"
                    % (
                        float(raw.get("cpu_percent", 0.0) or 0.0),
                        float(raw.get("memory_mb", 0.0) or 0.0),
                    )
                )
            elif state == "connecting":
                self._set_status("Conectando ao pool...")
            elif state == "error":
                self._set_status("Erro no minerador Python")
        self._update_estimate()

    def _handle_pool_stats(self, stats: PoolStats) -> None:
        self.pool_stats = stats
        if stats.error:
            self.lbl_pool_balance.config(text="offline")
            return
        self.lbl_pool_balance.config(text=fmt_rvn(stats.balance_rvn))
        self.lbl_total_paid.config(text=fmt_rvn(stats.paid_rvn))
        self.lbl_workers.config(text=str(stats.workers))
        if stats.network_hashrate_hs > 0:
            self.network_hashrate = stats.network_hashrate_hs
        self._update_estimate()

    def _update_estimate(self) -> None:
        if self.current_hashrate > 0 and self.network_hashrate > 0:
            # Ravencoin: 2500 RVN por bloco, ~1 bloco/minuto => 1440 blocos/dia.
            daily = (self.current_hashrate / self.network_hashrate) * 2500.0 * 1440.0
            self.lbl_est_day.config(text=f"{daily:.4f} RVN")
        else:
            self.lbl_est_day.config(text="—")

    def _update_stats_labels(self, reset: bool = False) -> None:
        if reset:
            self.lbl_hashrate.config(text="0 H/s")
            self.lbl_accepted.config(text="0")
            self.lbl_rejected.config(text="0")
            self.lbl_uptime.config(text="00:00:00")
            self.lbl_pool_balance.config(text="—")
            self.lbl_total_paid.config(text="—")
            self.lbl_workers.config(text="0")
            self.lbl_est_day.config(text="—")

    # ------------------------------------------------------------- Transfer
    def transfer_to_wallet(self) -> None:
        if self.transfer_busy:
            return
        cfg = self._collect_config_from_ui(show_errors=True)
        if cfg is None:
            return
        self.cfg = cfg

        if not cfg.get("rpc_enabled"):
            message = (
                "O RPC do nó Ravencoin não está habilitado.\n\n"
                "Na mineração em pool, o próprio pool paga automaticamente para a carteira "
                f"{cfg['wallet']} quando o saldo atinge o limiar de pagamento do pool.\n\n"
                "Para usar o botão de transferência, habilite o RPC de um nó Ravencoin local "
                "que contenha os fondos a serem enviados.\n\n"
                "Deseja abrir o painel do pool?"
            )
            if messagebox.askyesno("RPC desabilitado", message):
                self.open_pool_dashboard()
            return

        self.transfer_busy = True
        self.btn_transfer.config(state="disabled")
        self._log("Consultando saldo do nó via RPC...")

        def fetch_balance() -> None:
            try:
                rpc = RavencoinRPC(cfg["rpc_url"], cfg["rpc_user"], cfg["rpc_password"])
                balance = rpc.get_balance()
                self.msg_queue.put(("rpc_balance", balance))
            except Exception as exc:
                self.msg_queue.put(("rpc_err", str(exc)))

        threading.Thread(target=fetch_balance, daemon=True).start()

    def _ask_transfer_confirmation(self, balance: float) -> None:
        if balance <= 0:
            self.transfer_busy = False
            self.btn_transfer.config(state="normal")
            messagebox.showinfo("Saldo insuficiente", "O nó não possui saldo disponível para transferir.")
            return

        cfg = self.cfg
        message = (
            f"Enviar todo o saldo do nó ({fmt_rvn(balance)}) para:\n\n"
            f"{cfg['wallet']}\n\n"
            "A taxa de rede será descontada do valor enviado. Confirmar?"
        )
        if not messagebox.askyesno("Confirmar transferência", message):
            self.transfer_busy = False
            self.btn_transfer.config(state="normal")
            return

        self._log("Enviando transação via RPC...")

        def send() -> None:
            try:
                rpc = RavencoinRPC(cfg["rpc_url"], cfg["rpc_user"], cfg["rpc_password"])
                txid = rpc.send_all(cfg["wallet"], subtract_fee=True)
                self.msg_queue.put(("rpc_ok", txid))
            except Exception as exc:
                self.msg_queue.put(("rpc_err", str(exc)))

        threading.Thread(target=send, daemon=True).start()

    # ------------------------------------------------------------- Dashboard
    def open_pool_dashboard(self) -> None:
        url = str(self.cfg.get("pool_stats_url", "")).strip()
        if "/api/" in url:
            base = url.split("/api/", 1)[0]
        elif url:
            parts = url.split("/")
            base = "/".join(parts[:3]) if len(parts) >= 3 else url
        else:
            base = "https://rvn.2miners.com"
        try:
            webbrowser.open(base)
            self._log(f"Abrindo painel do pool: {base}")
        except Exception as exc:
            self._log(f"Erro ao abrir navegador: {exc}")

    # ------------------------------------------------------------- Close
    def on_close(self) -> None:
        if self.running or self.proc is not None:
            self.stop_mining()
        self.destroy()


def main() -> None:
    app = MinerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
