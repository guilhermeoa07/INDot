"""Testes do modo didático em Python: KawPow, Stratum, adaptador e limites."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import miner_adapters
import py_kawpow as kawpow
import py_stratum
import python_miner
import rvn_miner_gui as gui

WALLET = "RQ68mmPT5ZidMo92RcugrvCmWtmTw9j5Kx"

# Dados reais capturados de rvn.2miners.com:6060 em dez/2026.
POOL_HEADER = "15073b7c90b25a47621c2904fb0651db614bf98ea217637b7e2de576a6ca84ab"
POOL_SEED = "5406e23ab785f662f91555fcde1e75fd756a50a9461cea1d027020ca5bccd29e"
POOL_TARGET = "00000000ffff0000000000000000000000000000000000000000000000000000"
POOL_NOTIFY = [
    "c2cf", POOL_HEADER, POOL_SEED, POOL_TARGET, True, 4671591, "1b0ba4bd"
]


class FakeResponse:
    def __init__(self, payload=b"{}"):
        self._body = payload if isinstance(payload, bytes) else str(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeSocket:
    def __init__(self):
        self.sent = []

    def sendall(self, data):
        for line in data.decode("utf-8").splitlines():
            if line.strip():
                self.sent.append(line)

    def last_json(self):
        return json.loads(self.sent[-1])


class KeccakTests(unittest.TestCase):
    def test_pure_python_keccak_vectors(self):
        self.assertEqual(
            kawpow._keccak_py(b"", 256).hex(),
            "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",
        )
        self.assertEqual(
            kawpow._keccak_py(b"", 512).hex()[:32],
            "0eab42de4c3ceb9235fc91acffe746b2",
        )
        self.assertEqual(
            kawpow._keccak_py(b"abc", 256).hex(),
            "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45",
        )
        self.assertEqual(
            kawpow._keccak_py(b"abc", 512).hex(),
            "18587dc2ea106b9a1563e32b3312421ca164c7f1f07bc922a9c83d77cea3a1e5"
            "d0c69910739025372dc14ac9642629379540c17e2a65b19d77aa511a9d00bb96",
        )

    def test_fixed_length_fast_paths_match_generic(self):
        data32 = bytes(range(32))
        data64 = bytes(range(64))
        self.assertEqual(
            kawpow.keccak256_32_py(data32),
            kawpow._keccak_py(data32, 256),
        )
        self.assertEqual(
            kawpow.keccak512_64_py(data64),
            kawpow._keccak_py(data64, 512),
        )

    def test_epoch_622_seed_matches_pool(self):
        seed = kawpow.calculate_epoch_seed(622)
        self.assertEqual(seed.hex(), POOL_SEED)
        # Caminho 100% Python também precisa bater.
        seed_py = b"\x00" * 32
        for _ in range(622):
            seed_py = kawpow.keccak256_32_py(seed_py)
        self.assertEqual(seed_py.hex(), POOL_SEED)


class KawPowTests(unittest.TestCase):
    def test_epoch_and_sizes(self):
        self.assertEqual(kawpow.epoch_from_block(4671591), 622)
        self.assertEqual(kawpow.epoch_from_block(0), 0)
        self.assertEqual(kawpow.calculate_light_cache_num_items(0), 262139)
        self.assertEqual(kawpow.calculate_full_dataset_num_items(0), 8388593)
        self.assertEqual(kawpow.calculate_light_cache_num_items(622), 1535987)
        self.assertEqual(kawpow.calculate_full_dataset_num_items(622), 49151987)
        self.assertEqual(kawpow.find_largest_prime(10), 7)

    def test_constants(self):
        self.assertEqual(kawpow.PERIOD_LENGTH, 3)
        self.assertEqual(kawpow.NUM_LANES, 16)
        self.assertEqual(kawpow.NUM_REGS, 32)
        self.assertEqual(kawpow.L1_CACHE_NUM_ITEMS, 4096)
        self.assertEqual(len(kawpow.TEST_L1_EPOCH0), 20)
        self.assertEqual(kawpow.RAVENCOIN_KAWPOW[0], 0x72)
        self.assertEqual(kawpow.RAVENCOIN_KAWPOW[-1], 0x57)

    def test_hash_meets_target_boundaries(self):
        target = int("00000000ffff0000000000000000000000000000000000000000000000000000", 16)
        target_bytes = target.to_bytes(32, "big")
        self.assertTrue(kawpow.meets_target(target_bytes, target))
        lower = (target - 1).to_bytes(32, "big")
        self.assertTrue(kawpow.meets_target(lower, target))
        higher = (target + 1).to_bytes(32, "big")
        self.assertFalse(kawpow.meets_target(higher, target))
        self.assertFalse(kawpow.meets_target(b"\xff" * 32, target))
        self.assertTrue(kawpow.meets_target(b"\x00" * 32, target))

    def test_synthetic_hash_is_deterministic(self):
        # Cache sintético minúsculo: exercita todo o caminho do hash sem
        # depender da construção do cache real da época 0.
        context = kawpow.EpochContext(
            epoch=0,
            cache=bytes(64 * 4),
            cache_num_items=4,
            full_num_items=32,
            l1_words=[0] * kawpow.L1_CACHE_NUM_ITEMS,
        )
        final1, mix1 = kawpow.kawpow_hash(context, bytes(32), 0, 0)
        final2, mix2 = kawpow.kawpow_hash(context, bytes(32), 0, 0)
        final3, mix3 = kawpow.kawpow_hash(context, bytes(32), 1, 0)
        self.assertEqual(final1, final2)
        self.assertEqual(mix1, mix2)
        self.assertEqual(len(final1), 32)
        self.assertEqual(len(mix1), 32)
        self.assertNotEqual(final1, final3)
        self.assertNotEqual(mix1, mix3)
        # Valor de regressão calculado com o Keccak em Python puro.
        self.assertEqual(
            final1.hex(),
            "c654ed0593f1a67e95bc61e17a43edf656d019d4df93821eab43b45db6e38d9d",
        )
        self.assertEqual(
            mix1.hex(),
            "10192bd11ba7bf0bd406a637b8c50b324a51efcff8b7de41bd51dba9880230c7",
        )

    def test_official_vector_when_epoch0_cache_exists(self):
        cache_path = ROOT / "cache" / "kawpow_epoch_0_light_cache_v1.bin"
        l1_path = ROOT / "cache" / "kawpow_epoch_0_l1_cache_v1.bin"
        if not (cache_path.is_file() and l1_path.is_file()):
            self.skipTest("cache da época 0 não está em cache/; teste vetorial oficial é opcional")
        import struct

        with cache_path.open("rb") as fh:
            cache = bytearray(fh.read())
        with l1_path.open("rb") as fh:
            l1 = list(struct.unpack("<%dI" % kawpow.L1_CACHE_NUM_ITEMS, fh.read()))
        context = kawpow.EpochContext(
            0,
            cache,
            kawpow.calculate_light_cache_num_items(0),
            kawpow.calculate_full_dataset_num_items(0),
            l1,
        )
        self.assertEqual(tuple(l1[:20]), kawpow.TEST_L1_EPOCH0)
        vec = kawpow.TEST_VECTORS[0]
        final, mix = kawpow.kawpow_hash(
            context, bytes.fromhex(vec["header"]), int(vec["nonce"], 16), vec["block"]
        )
        self.assertEqual(mix.hex(), vec["mix"])
        self.assertEqual(final.hex(), vec["final"])


class StratumTests(unittest.TestCase):
    def test_parse_notify_7_params(self):
        job = py_stratum.parse_notify(POOL_NOTIFY, extra_nonce=0x0603141B00000000)
        self.assertEqual(job.job_id, "c2cf")
        self.assertEqual(job.header_hex, POOL_HEADER)
        self.assertEqual(job.seed_hex, POOL_SEED)
        self.assertEqual(job.epoch, 622)
        self.assertEqual(job.height, 4671591)
        self.assertTrue(job.clean_jobs)
        self.assertEqual(job.bits, "1b0ba4bd")
        self.assertEqual(job.start_nonce, 0x0603141B00000000)
        self.assertEqual(job.target_int, int(POOL_TARGET, 16))
        self.assertEqual(job.target_hex, "0x" + POOL_TARGET)

    def test_parse_notify_4_params_uses_current_target(self):
        target_hex = "0x" + "00" * 2 + "ff" * 30
        job = py_stratum.parse_notify(
            ["job1", POOL_SEED, POOL_HEADER, 4671591],
            current_target=int(target_hex, 16),
            current_target_hex=target_hex,
        )
        self.assertEqual(job.job_id, "job1")
        self.assertEqual(job.header_hex, POOL_HEADER)
        self.assertEqual(job.height, 4671591)
        self.assertEqual(job.target_hex, target_hex)
        self.assertFalse(job.clean_jobs)

    def test_extranonce_and_difficulty(self):
        self.assertEqual(
            py_stratum.parse_extranonce("0603141b"), 0x0603141B00000000
        )
        self.assertEqual(py_stratum.parse_extranonce("0x51"), 0x5100000000000000)
        target = py_stratum.target_from_difficulty(1.0)
        self.assertEqual(target, py_stratum.DIFF1_TARGET)
        self.assertEqual(py_stratum.target_from_difficulty(2.0), py_stratum.DIFF1_TARGET // 2)
        with self.assertRaises(ValueError):
            py_stratum.parse_extranonce("xyz")

    def test_submit_params_format(self):
        params = py_stratum.format_submit_params(
            WALLET + ".rig1", "c2cf", 0x0603141B00000001, POOL_HEADER, "ab" * 32
        )
        self.assertEqual(params[0], WALLET + ".rig1")
        self.assertEqual(params[1], "c2cf")
        self.assertEqual(params[2], "0x0603141b00000001")
        self.assertEqual(params[3], "0x" + POOL_HEADER)
        self.assertEqual(params[4], "0x" + "ab" * 32)

    def test_client_flow_without_network(self):
        jobs = []
        results = []
        client = py_stratum.StratumClient(
            WALLET, "rig1", "pool.invalid", 6060,
            on_job=jobs.append,
            on_share_result=lambda ok, info, reason: results.append((ok, info, reason)),
        )
        sock = FakeSocket()

        # subscribe -> authorize
        client._handle_line(sock, json.dumps({"id": 1, "result": ["sess", "0603141b"], "error": None}))
        auth = sock.last_json()
        self.assertEqual(auth["method"], "mining.authorize")
        self.assertEqual(auth["params"], [WALLET + ".rig1", "x"])
        self.assertEqual(client._extra_nonce, 0x0603141B00000000)

        # authorize ok
        client._handle_line(sock, json.dumps({"id": 3, "result": True, "error": None}))
        self.assertTrue(client.authorized)
        self.assertTrue(client.connected)

        # set_target + notify
        client._handle_line(
            sock,
            json.dumps({"id": None, "method": "mining.set_target", "params": ["ff" * 32]}),
        )
        client._handle_line(
            sock,
            json.dumps({"id": None, "method": "mining.notify", "params": POOL_NOTIFY}),
        )
        self.assertEqual(len(jobs), 1)
        job = jobs[-1]
        self.assertEqual(job.epoch, 622)
        self.assertEqual(job.start_nonce, 0x0603141B00000000)

        # submit share
        client.submit_share(job.job_id, job.header_hex, job.start_nonce + 5, "cd" * 32)
        client._flush_outgoing(sock)
        submit = sock.last_json()
        self.assertEqual(submit["method"], "mining.submit")
        self.assertEqual(submit["params"][2], "0x0603141b00000005")
        self.assertEqual(submit["params"][3], "0x" + POOL_HEADER)
        self.assertEqual(submit["params"][4], "0x" + "cd" * 32)

        # accepted
        client._handle_line(sock, json.dumps({"id": submit["id"], "result": True, "error": None}))
        self.assertEqual(results[-1][0], True)
        self.assertEqual(results[-1][1]["nonce"], job.start_nonce + 5)

        # rejected
        client.submit_share(job.job_id, job.header_hex, 7, "ef" * 32)
        client._flush_outgoing(sock)
        submit2 = sock.last_json()
        client._handle_line(
            sock,
            json.dumps({"id": submit2["id"], "result": False, "error": [21, "stale", None]}),
        )
        self.assertFalse(results[-1][0])
        self.assertIn("stale", results[-1][2])


class PythonAdapterTests(unittest.TestCase):
    def cfg(self, **overrides):
        base = {
            "wallet": WALLET,
            "worker": "rig1",
            "pool_host": "rvn.2miners.com",
            "pool_port": 6060,
            "pool_password": "x",
            "api_host": "127.0.0.1",
            "api_port": 4067,
            "extra_args": ["--temperature-limit", "80", "--ssl"],
            "python_cpu_limit_percent": 90,
        }
        base.update(overrides)
        return base

    def test_get_adapter(self):
        adapter = miner_adapters.get_adapter("python")
        self.assertIsInstance(adapter, miner_adapters.PythonAdapter)
        self.assertEqual(adapter.name, "python")
        self.assertIsInstance(miner_adapters.get_adapter("py"), miner_adapters.PythonAdapter)

    def test_build_command_uses_cpu_limit_and_whitelists_extra_args(self):
        adapter = miner_adapters.get_adapter("python")
        cmd = adapter.build_command(self.cfg())
        self.assertEqual(cmd[0], sys.executable or "python3")
        self.assertIn("python_miner.py", cmd[2])
        self.assertIn("--wallet", cmd)
        self.assertEqual(cmd[cmd.index("--wallet") + 1], WALLET)
        self.assertEqual(cmd[cmd.index("--worker") + 1], "rig1")
        self.assertEqual(cmd[cmd.index("--pool-host") + 1], "rvn.2miners.com")
        self.assertEqual(cmd[cmd.index("--pool-port") + 1], "6060")
        self.assertEqual(cmd[cmd.index("--cpu-limit") + 1], "0.90")
        self.assertIn("--ssl", cmd)
        self.assertNotIn("--temperature-limit", cmd)
        self.assertEqual(adapter.stats_url(self.cfg()), "http://127.0.0.1:4067/stats")

    def test_cpu_limit_is_clamped_to_90(self):
        self.assertEqual(miner_adapters.clamp_python_cpu_percent(150), 90.0)
        self.assertEqual(miner_adapters.clamp_python_cpu_percent("75"), 75.0)
        self.assertEqual(miner_adapters.clamp_python_cpu_percent(1), 5.0)
        self.assertEqual(miner_adapters.clamp_python_cpu_percent("abc"), 90.0)
        adapter = miner_adapters.get_adapter("python")
        cmd = adapter.build_command(self.cfg(python_cpu_limit_percent=200))
        self.assertEqual(cmd[cmd.index("--cpu-limit") + 1], "0.90")

    def test_parse_stats(self):
        adapter = miner_adapters.get_adapter("python")
        stats = adapter.parse_stats(
            {
                "hashrate_hs": 0.5,
                "accepted": 2,
                "rejected": 1,
                "uptime": 77,
                "status": "mining",
            }
        )
        self.assertEqual(stats.hashrate_hs, 0.5)
        self.assertEqual(stats.accepted, 2)
        self.assertEqual(stats.rejected, 1)
        self.assertEqual(stats.uptime_s, 77)
        self.assertEqual(stats.raw["status"], "mining")

    def test_request_python_stop(self):
        with mock.patch("urllib.request.build_opener") as builder:
            builder.return_value.open.return_value = FakeResponse(b'{"ok":true}')
            self.assertTrue(miner_adapters.request_python_stop(self.cfg(), timeout=1.0))
            req = builder.return_value.open.call_args[0][0]
            self.assertEqual(req.full_url, "http://127.0.0.1:4067/stop")
            self.assertEqual(req.get_method(), "POST")
        with mock.patch("urllib.request.build_opener") as builder:
            builder.return_value.open.side_effect = OSError("recusado")
            self.assertFalse(miner_adapters.request_python_stop(self.cfg(), timeout=1.0))


class ResourceGuardTests(unittest.TestCase):
    def test_compute_workers_never_exceeds_90_percent(self):
        self.assertEqual(python_miner.compute_workers(8, 0.90), (7, 0.90))
        self.assertEqual(python_miner.compute_workers(10, 0.90), (9, 0.90))
        self.assertEqual(python_miner.compute_workers(12, 0.90), (10, 0.90))
        self.assertEqual(python_miner.compute_workers(8, 0.50), (4, 0.50))
        self.assertEqual(python_miner.compute_workers(8, 0.90, requested=2), (2, 0.90))
        # Pedido acima do limite é cortado.
        self.assertEqual(python_miner.compute_workers(8, 0.90, requested=99), (7, 0.90))
        # Limite acima de 90% é forçado para 90%.
        self.assertEqual(python_miner.compute_workers(10, 2.0), (9, 0.90))
        # Sempre pelo menos 1 worker.
        self.assertEqual(python_miner.compute_workers(1, 0.10), (1, 0.10))

    def test_clamp_cpu_limit(self):
        self.assertEqual(python_miner.clamp_cpu_limit(0.9), 0.9)
        self.assertEqual(python_miner.clamp_cpu_limit(5.0), 0.9)
        self.assertEqual(python_miner.clamp_cpu_limit(-1), 0.05)
        self.assertEqual(python_miner.clamp_cpu_limit("x"), 0.9)

    def test_stats_state_defaults(self):
        state = python_miner.StatsState()
        snap = state.snapshot()
        self.assertEqual(snap["cpu_limit_percent"], 90.0)
        self.assertEqual(snap["status"], "starting")
        self.assertIn("hashrate_hs", snap)
        state.update(status="mining")
        state.increment("accepted")
        snap = state.snapshot()
        self.assertEqual(snap["status"], "mining")
        self.assertEqual(snap["accepted"], 1)

    def test_total_memory_detected(self):
        self.assertGreater(python_miner.total_memory_bytes(), 0)


class GuiPythonModeTests(unittest.TestCase):
    def test_defaults_and_types(self):
        self.assertIn("python", gui.MINER_TYPES)
        self.assertEqual(gui.DEFAULT_CONFIG["python_cpu_limit_percent"], 90)
        self.assertEqual(gui.DEFAULT_CONFIG["miner_type"], "t-rex")


if __name__ == "__main__":
    unittest.main()
