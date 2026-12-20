"""Expose a small, role-specific SIC tool set to a Strands Agent."""

import json
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path

import httpx
from mcp import StdioServerParameters, stdio_client
from strands.tools.mcp import MCPClient

SERVER = Path(__file__).resolve().parent / "node_modules/sic-escrow-mcp/dist/mcp.js"
READ = {"sic_config", "sic_quote", "sic_read_task", "sic_list_tasks"}
WRITE = {
    "poster": {"sic_post_task", "sic_assign_worker", "sic_accept", "sic_cancel", "sic_refund"},
    "worker": {"sic_claim", "sic_submit", "sic_finalize"},
}


def check_chain(chain_id, writes):
    if chain_id == 8453:
        if os.environ.get("SIC_MAINNET") != "true" or writes:
            raise ValueError("Base requires SIC_MAINNET=true and is read-only here")
    elif chain_id not in (31337, 1337, 84532):
        raise ValueError("Unsupported chain")
    if writes and chain_id not in (31337, 1337):
        raise ValueError("This integration only signs on local Anvil")


@contextmanager
def sic_tools(*, role, rpc_url, escrow, usdc, allow_writes=False, signing_key=None, max_usdc="1"):
    """Yield Strands tools while the role's private MCP process is alive."""
    if role not in WRITE or type(allow_writes) is not bool:
        raise ValueError("Choose poster or worker and use a boolean write opt-in")
    if allow_writes != (signing_key is not None):
        raise ValueError("Writes require both explicit opt-in and a separate signer")
    if allow_writes:
        if not isinstance(signing_key, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", signing_key):
            raise ValueError("Provide a disposable local signing key")
        if not re.fullmatch(r"http://127\.0\.0\.1:\d+", rpc_url):
            raise ValueError("Only loopback URLs may receive writes")
    if not re.fullmatch(r"(?:0|[1-9]\d?)(?:\.\d{1,6})?", max_usdc) or not int(max_usdc.replace(".", "")):
        raise ValueError("Use a positive amount below 100 USDC with at most six decimals")
    server = shutil.which("node")
    if not server or not SERVER.is_file():
        raise RuntimeError("Install Node.js and run npm ci --ignore-scripts")
    request = {"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}
    response = httpx.post(rpc_url, json=request, trust_env=False, timeout=5)
    response.raise_for_status()
    chain = int(response.json()["result"], 16)
    check_chain(chain, allow_writes)
    env = {
        "SIC_RPC_URL": rpc_url,
        "SIC_ESCROW_ADDRESS": escrow,
        "SIC_USDC_ADDRESS": usdc,
        "SIC_MAINNET": str(chain == 8453).lower(),
        "SIC_MCP_ALLOW_WRITES": str(allow_writes).lower(),
        "SIC_MCP_MAX_TASK_USDC": max_usdc,
    }
    names = READ.copy()
    if allow_writes:
        env["SIC_PRIVATE_KEY"] = signing_key
        names.update(WRITE[role])
    params = StdioServerParameters(command=server, args=[str(SERVER)], env=env)
    with MCPClient(lambda: stdio_client(params), tool_filters={"allowed": sorted(names)}) as client:
        tools = client.list_tools_sync()
        if {t.tool_name for t in tools} != names:
            raise RuntimeError("Unexpected SIC tool set")
        yield tools


def result(reply):
    """Decode one direct agent.tool call. Do not echo raw tool errors or credentials."""
    if reply["status"] != "success":
        raise RuntimeError("SIC tool declined the request")
    return json.loads(reply["content"][0]["text"])
