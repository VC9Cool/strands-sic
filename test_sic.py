"""Offline policy and settlement checks. No RPC or credentials needed."""

import os
import secrets
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from demo import SPEC, digest, verify_acceptance, verify_delivery
from sic_strands import READ, WRITE, check_chain, result, sic_tools

LOCAL = dict(rpc_url="http://127.0.0.1:8545", usdc="0x" + "1" * 40, escrow="0x" + "2" * 40)


class Policy(unittest.TestCase):
    def test_base_requires_exact_opt_in_and_is_read_only(self):
        for opt in ["", "false", "1", "TRUE"]:
            with patch.dict(os.environ, SIC_MAINNET=opt), self.assertRaises(ValueError):
                check_chain(8453, False)
        with patch.dict(os.environ, SIC_MAINNET="true"):
            check_chain(8453, False)
            with self.assertRaises(ValueError):
                check_chain(8453, True)

    def test_unknown_chain_and_testnet_writes(self):
        for chain, writes in [(1, False), (0, True), (84532, True)]:
            with self.assertRaises(ValueError):
                check_chain(chain, writes)
        check_chain(84532, False)
        check_chain(31337, True)
        check_chain(1337, True)

    def test_preflight_blocks_invalid_settings_before_network(self):
        key = "0x" + secrets.token_hex(32)
        cases = [
            dict(role="arbiter"), dict(allow_writes="false"), dict(signing_key=key),
            dict(allow_writes=True), dict(allow_writes=True, signing_key="bad"),
            dict(allow_writes=True, signing_key=key, rpc_url="https://example.org"),
            dict(allow_writes=True, signing_key=key, rpc_url="http://127.0.0.1:1@example.org"),
        ]
        cases += [dict(max_usdc=v) for v in ("0", "0.00", "-1", "1.0000001", "1e2", "100")]
        with patch("sic_strands.httpx.post") as post:
            for case in cases:
                params = {**LOCAL, "role": "worker", **case}
                with self.assertRaises(ValueError), sic_tools(**params):
                    self.fail("unexpected session")
            post.assert_not_called()

    @patch("sic_strands.httpx.post")
    @patch("sic_strands.MCPClient")
    @patch("sic_strands.stdio_client")
    def test_only_the_selected_role_reaches_strands(self, stdio, client, post):
        post.return_value.json.return_value = {"result": "0x7a69"}
        session = client.return_value.__enter__.return_value
        self.assertTrue(WRITE["poster"].isdisjoint(WRITE["worker"]))
        with patch.dict(os.environ, SIC_MAINNET="true", SIC_PRIVATE_KEY="ignored",
                        PRIVATE_KEY="ignored", SIC_MCP_ALLOW_WRITES="true"):
            for role, writes in [("poster", False), ("poster", True), ("worker", True)]:
                names = READ | (WRITE[role] if writes else set())
                session.list_tools_sync.return_value = [SimpleNamespace(tool_name=n) for n in names]
                key = "0x" + secrets.token_hex(32) if writes else None
                with sic_tools(role=role, **LOCAL, allow_writes=writes, signing_key=key):
                    client.call_args.args[0]()
                    env = stdio.call_args.args[0].env
                    self.assertEqual(env["SIC_MAINNET"], "false")
                    self.assertEqual(env["SIC_MCP_ALLOW_WRITES"], str(writes).lower())
                    self.assertTrue(env.get("SIC_PRIVATE_KEY") == key)
                    self.assertNotIn("PRIVATE_KEY", env)
                    self.assertEqual(set(client.call_args.kwargs["tool_filters"]["allowed"]), names)
                    self.assertNotIn("sic_resolve", names)
            with self.assertRaises(RuntimeError), sic_tools(role="poster", **LOCAL):
                self.fail("unexpected tool list")

    def test_raw_server_errors_stay_private(self):
        with self.assertRaisesRegex(RuntimeError, "^SIC tool declined the request$"):
            result({"status": "error", "content": [{"text": "local diagnostics"}]})


class Settlement(unittest.TestCase):
    worker = "0x" + "a" * 40

    def test_delivery_checks_content_and_bytes(self):
        delivery = '{"median_ms":20,"used":5}'
        job = dict(statusName="Submitted", worker=self.worker, specHash=digest(SPEC),
                   amount="731299", resultHash=digest(delivery))
        verify_delivery(job, self.worker, delivery)
        wrong = '{"median_ms":21,"used":5}'
        for change, body in [
            ({}, delivery + " "), (dict(resultHash=digest(wrong)), wrong),
            (dict(amount="731298"), delivery), (dict(worker=LOCAL["escrow"]), delivery),
            (dict(statusName="Open"), delivery), (dict(specHash=digest(SPEC + " ")), delivery),
        ]:
            with self.assertRaises(RuntimeError):
                verify_delivery({**job, **change}, self.worker, body)

    def test_accepted_event_binds_contract_task_worker_and_split(self):
        event = dict(address=LOCAL["escrow"], data=f"0x{727643:064x}{3656:064x}",
                     topics=[digest("TaskAccepted(uint256,address,uint256,uint256)"),
                             f"0x{1:064x}", "0x" + self.worker[2:].zfill(64)])
        args = (LOCAL["escrow"], 1, self.worker, 727643, 3656)
        verify_acceptance(dict(status="0x1", logs=[event]), *args)
        for logs in [[], [event, event], [{**event, "address": LOCAL["usdc"]}],
                     [{**event, "data": f"0x{727644:064x}{3655:064x}"}],
                     [{**event, "topics": event["topics"][:2]}]]:
            with self.assertRaises(RuntimeError):
                verify_acceptance(dict(status="0x1", logs=logs), *args)
        with self.assertRaises(RuntimeError):
            verify_acceptance(dict(status="0x0", logs=[event]), *args)
