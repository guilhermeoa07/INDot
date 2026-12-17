import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import miner_adapters
import rvn_address
import rvn_miner_gui as gui
import wallet_services

WALLET = "RQ68mmPT5ZidMo92RcugrvCmWtmTw9j5Kx"


class FakeResponse:
    def __init__(self, payload, status=200):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        self._body = payload
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def base_cfg(**overrides):
    cfg = {
        "wallet": WALLET,
        "worker": "rig1",
        "pool_host": "rvn.2miners.com",
        "pool_port": 6060,
        "pool_password": "x",
        "miner_path": "miner-bin",
        "api_host": "127.0.0.1",
        "api_port": 4067,
        "extra_args": [],
    }
    cfg.update(overrides)
    return cfg


class AddressTests(unittest.TestCase):
    def test_user_wallet_is_valid(self):
        self.assertTrue(rvn_address.is_valid_rvn_address(WALLET))

    def test_corrupted_checksum_is_invalid(self):
        corrupted = WALLET[:-1] + ("y" if WALLET[-1] != "y" else "z")
        self.assertFalse(rvn_address.is_valid_rvn_address(corrupted))

    def test_non_rvn_addresses_are_invalid(self):
        self.assertFalse(rvn_address.is_valid_rvn_address(""))
        self.assertFalse(rvn_address.is_valid_rvn_address(None))
        self.assertFalse(rvn_address.is_valid_rvn_address("1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"))


class CommandTests(unittest.TestCase):
    def test_trex_command(self):
        cmd = miner_adapters.get_adapter("t-rex").build_command(base_cfg())
        self.assertEqual(cmd[0], "miner-bin")
        self.assertIn("-a", cmd)
        self.assertEqual(cmd[cmd.index("-a") + 1], "kawpow")
        self.assertIn("stratum+tcp://rvn.2miners.com:6060", cmd)
        self.assertIn(f"{WALLET}.rig1", cmd)
        self.assertEqual(cmd[cmd.index("--api-bind-http") + 1], "127.0.0.1:4067")

    def test_lolminer_command(self):
        cmd = miner_adapters.get_adapter("lolminer").build_command(base_cfg())
        self.assertEqual(cmd[cmd.index("--algo") + 1], "KAWPOW")
        self.assertEqual(cmd[cmd.index("--pool") + 1], "rvn.2miners.com:6060")
        self.assertEqual(cmd[cmd.index("--apihost") + 1], "127.0.0.1")
        self.assertEqual(cmd[cmd.index("--apiport") + 1], "4067")

    def test_srbminer_command(self):
        cmd = miner_adapters.get_adapter("srbminer").build_command(base_cfg())
        self.assertEqual(cmd[cmd.index("--algorithm") + 1], "kawpow")
        self.assertIn("--api-enable", cmd)
        self.assertEqual(cmd[cmd.index("--api-port") + 1], "4067")

    def test_teamredminer_command(self):
        cmd = miner_adapters.get_adapter("teamredminer").build_command(base_cfg())
        self.assertEqual(cmd[cmd.index("-a") + 1], "kawpow")
        self.assertEqual(cmd[cmd.index("--api_listen") + 1], "127.0.0.1:4067")

    def test_extra_args_appended(self):
        cmd = miner_adapters.get_adapter("t-rex").build_command(
            base_cfg(extra_args=["--intensity", "20"])
        )
        self.assertEqual(cmd[-2:], ["--intensity", "20"])

    def test_demo_command_empty(self):
        self.assertEqual(miner_adapters.get_adapter("demo").build_command(base_cfg()), [])

    def test_unknown_adapter(self):
        with self.assertRaises(ValueError):
            miner_adapters.get_adapter("nao-existe")


class ParseTests(unittest.TestCase):
    def test_trex_parse(self):
        stats = miner_adapters.get_adapter("t-rex").parse_stats(
            {
                "hashrate": 12345678.0,
                "shares": {"accepted": [10, 5], "rejected": [1, 0]},
                "uptime": 3600,
            }
        )
        self.assertEqual(stats.hashrate_hs, 12345678.0)
        self.assertEqual(stats.accepted, 15)
        self.assertEqual(stats.rejected, 1)
        self.assertEqual(stats.uptime_s, 3600)

    def test_lolminer_parse_scales_units(self):
        stats = miner_adapters.get_adapter("lolminer").parse_stats(
            {
                "Workers": [
                    {"Hashrate": 12.5, "HashrateUnit": "MH/s"},
                    {"Hashrate": 7.5, "HashrateUnit": "MH/s"},
                ],
                "Session": {"Accepted": 4, "Rejected": 1, "StartupTime": 120},
            }
        )
        self.assertEqual(stats.hashrate_hs, 20_000_000.0)
        self.assertEqual(stats.accepted, 4)
        self.assertEqual(stats.rejected, 1)
        self.assertEqual(stats.uptime_s, 120)

    def test_srbminer_parse(self):
        stats = miner_adapters.get_adapter("srbminer").parse_stats(
            {
                "hashrate": {"total": [1000, 2000]},
                "shares": {"accepted": 8, "rejected": 2},
                "uptime": 90,
            }
        )
        self.assertEqual(stats.hashrate_hs, 3000.0)
        self.assertEqual(stats.accepted, 8)
        self.assertEqual(stats.rejected, 2)
        self.assertEqual(stats.uptime_s, 90)

    def test_teamredminer_parse(self):
        stats = miner_adapters.get_adapter("teamredminer").parse_stats(
            {"SUMMARY": [{"Kawpow": 25.0, "Accepted": 7, "Rejected": 0, "Elapsed": 600}]}
        )
        self.assertEqual(stats.hashrate_hs, 25_000_000.0)
        self.assertEqual(stats.accepted, 7)
        self.assertEqual(stats.uptime_s, 600)

    def test_malformed_data_does_not_raise(self):
        for kind in ("t-rex", "lolminer", "srbminer", "teamredminer"):
            stats = miner_adapters.get_adapter(kind).parse_stats({"lixo": [1, 2, 3]})
            self.assertEqual(stats.hashrate_hs, 0.0)
            self.assertEqual(stats.accepted, 0)
            self.assertEqual(stats.rejected, 0)

    def test_demo_stats(self):
        adapter = miner_adapters.get_adapter("demo")
        stats = miner_adapters.fetch_miner_stats(adapter, {})
        self.assertGreater(stats.hashrate_hs, 0.0)
        self.assertTrue(stats.raw.get("demo"))


class PoolTests(unittest.TestCase):
    def test_normalize_2miners(self):
        data = {
            "stats": {
                "balance": 1.5,
                "paid": 2.5,
                "workers": 3,
                "currentHashrate": 1_000_000,
            }
        }
        stats = wallet_services._normalize_pool(data, "rvn.2miners.com")
        self.assertAlmostEqual(stats.balance_rvn, 1.5)
        self.assertAlmostEqual(stats.paid_rvn, 2.5)
        self.assertEqual(stats.workers, 3)
        self.assertEqual(stats.current_hashrate_hs, 1_000_000)

    def test_normalize_herominers_atomic_units(self):
        data = {
            "stats": {
                "balance": 150_000_000,
                "paid": 250_000_000,
                "workers": 2,
                "hashrate": 500_000,
            }
        }
        stats = wallet_services._normalize_pool(data, "rvn.herominers.com")
        self.assertAlmostEqual(stats.balance_rvn, 1.5)
        self.assertAlmostEqual(stats.paid_rvn, 2.5)
        self.assertEqual(stats.workers, 2)

    def test_fetch_pool_stats_404_returns_zero(self):
        err = urllib.error.HTTPError("http://x", 404, "Not Found", {}, io.BytesIO(b""))
        with mock.patch("urllib.request.urlopen", side_effect=err):
            stats = wallet_services.fetch_pool_stats(
                "https://rvn.2miners.com/api/accounts/{wallet}", WALLET
            )
        self.assertEqual(stats.error, "")
        self.assertEqual(stats.balance_rvn, 0.0)

    def test_fetch_pool_stats_network_error(self):
        with mock.patch(
            "urllib.request.urlopen", side_effect=urllib.error.URLError("sem rede")
        ):
            stats = wallet_services.fetch_pool_stats("https://example.invalid/{wallet}", WALLET)
        self.assertIn("Erro de rede", stats.error)

    def test_fetch_pool_stats_success(self):
        payload = {"stats": {"balance": 4.2, "paid": 1.0, "workers": 1, "currentHashrate": 5}}
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(payload)):
            stats = wallet_services.fetch_pool_stats("https://rvn.2miners.com/api/accounts/{wallet}", WALLET)
        self.assertAlmostEqual(stats.balance_rvn, 4.2)
        self.assertEqual(stats.workers, 1)

    def test_fetch_network_hashrate(self):
        payload = {"nodes": [{"networkhashps": "385593592595.6"}]}
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(payload)):
            value = wallet_services.fetch_network_hashrate("https://rvn.2miners.com/api/stats")
        self.assertAlmostEqual(value, 385593592595.6)

    def test_fetch_network_hashrate_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("falha")):
            self.assertEqual(wallet_services.fetch_network_hashrate("https://x"), 0.0)


class RPCTests(unittest.TestCase):
    def test_get_balance(self):
        rpc = wallet_services.RavencoinRPC("127.0.0.1:8766", "user", "secret")
        response = {"result": 1.25, "error": None}
        with mock.patch("urllib.request.build_opener") as mocked_builder:
            mocked_builder.return_value.open.return_value = FakeResponse(response)
            self.assertAlmostEqual(rpc.get_balance(), 1.25)
        req = mocked_builder.return_value.open.call_args[0][0]
        self.assertTrue(req.full_url.startswith("http://127.0.0.1:8766"))
        self.assertTrue(req.get_header("Authorization").startswith("Basic "))

    def test_rpc_error_is_raised(self):
        rpc = wallet_services.RavencoinRPC("http://127.0.0.1:8766", "user", "secret")
        response = {"result": None, "error": {"code": -6, "message": "Insufficient funds"}}
        with mock.patch("urllib.request.build_opener") as mocked_builder:
            mocked_builder.return_value.open.return_value = FakeResponse(response)
            with self.assertRaises(wallet_services.RPCError):
                rpc.call("sendtoaddress", ["addr", 1])

    def test_send_all_uses_full_balance(self):
        rpc = wallet_services.RavencoinRPC("http://127.0.0.1:8766", "user", "secret")
        with mock.patch.object(rpc, "get_balance", return_value=2.5), mock.patch.object(
            rpc, "call", return_value="abc123"
        ) as mocked_call:
            txid = rpc.send_all(WALLET)
        self.assertEqual(txid, "abc123")
        method, params = mocked_call.call_args[0]
        self.assertEqual(method, "sendtoaddress")
        self.assertEqual(params[0], WALLET)
        self.assertAlmostEqual(params[1], 2.5)
        self.assertTrue(params[4])

    def test_send_all_insufficient(self):
        rpc = wallet_services.RavencoinRPC("http://127.0.0.1:8766", "user", "secret")
        with mock.patch.object(rpc, "get_balance", return_value=0.0):
            with self.assertRaises(wallet_services.RPCError):
                rpc.send_all(WALLET)


class GuiHelperTests(unittest.TestCase):
    def test_fmt_hashrate(self):
        self.assertEqual(gui.fmt_hashrate(30_000_000), "30.00 MH/s")
        self.assertEqual(gui.fmt_hashrate(0), "0 H/s")

    def test_fmt_uptime(self):
        self.assertEqual(gui.fmt_uptime(3661), "01:01:01")

    def test_fmt_rvn(self):
        self.assertEqual(gui.fmt_rvn(1.23456), "1.2346 RVN")
        self.assertEqual(gui.fmt_rvn(None), "—")


if __name__ == "__main__":
    unittest.main()
