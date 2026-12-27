"""Reproduce SIC's DeployLocal flow on an isolated, temporary Anvil node."""

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from eth_account import Account
from eth_utils import keccak

ROOT = Path(__file__).resolve().parent
SIC_REV = "834b12def092c0008672f57defca35391e0a1e04"


def foundry(name):
    system = {"Windows": "win32", "Darwin": "darwin", "Linux": "linux"}[platform.system()]
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    exe = name + (".exe" if system == "win32" else "")
    return ROOT / "node_modules/@foundry-rs" / f"{name}-{system}-{arch}" / "bin" / exe


def checkout(path, repository, rev):
    if not path.exists():
        subprocess.run(["git", "init", "-q", path], check=True)
        subprocess.run(["git", "fetch", "-q", "--depth=1", f"https://github.com/{repository}.git", rev],
                       cwd=path, check=True)
        subprocess.run(["git", "checkout", "-q", "--detach", rev], cwd=path, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()
    if head != rev or subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=path).returncode:
        raise RuntimeError(f"Expected clean {repository} at {rev}")


def prepare():
    if not (ROOT / "node_modules").exists():
        subprocess.run([shutil.which("npm"), "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                       cwd=ROOT, check=True, stdout=sys.stderr)
    source = ROOT / ".lab" / SIC_REV
    checkout(source, "siccfo/sic-escrow", SIC_REV)
    lock = json.loads((source / "foundry.lock").read_text())
    for dependency in ["foundry-rs/forge-std", "OpenZeppelin/openzeppelin-contracts"]:
        dest = "lib/" + dependency.split("/")[1]
        checkout(source / dest, dependency, lock[dest]["tag"]["rev"])
    return source


def require(condition, problem):
    if not condition:
        raise RuntimeError(problem)


@contextmanager
def chain(source):
    # Strands and the demo never use any wallet supplied by the calling shell.
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA",
        "XDG_CONFIG_HOME", "COMSPEC", "PATHEXT", "LANG", "SHELL"
    }}
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with TemporaryDirectory() as temp, httpx.Client(trust_env=False, timeout=5) as client:
        def rpc(method, params=None):
            body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}
            r = client.post(url, json=body).json()
            require("result" in r, f"Local RPC failed: {method}")
            return r["result"]

        args = [foundry("anvil"), "--quiet", "--host", "127.0.0.1", "--port", str(port),
                "--chain-id", "31337", "--accounts", "1"]
        node = subprocess.Popen(args, cwd=temp, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                require(node.poll() is None, "Local Anvil could not start")
                try:
                    chain_id = int(rpc("eth_chainId"), 16)
                    break
                except httpx.ConnectError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Local Anvil did not respond")
            require(chain_id == 31337 and "anvil" in rpc("web3_clientVersion").lower()
                    and node.poll() is None, "Expected a new local Anvil chain")
            poster, worker = Account.create(), Account.create()
            for actor in [poster, worker]:
                rpc("anvil_setBalance", [actor.address, hex(10**20)])
            # The upstream deployment also funds a fixed test account. Mint one extra
            # mock USDC for our ephemeral poster instead of embedding a test mnemonic.
            run = subprocess.run(
                [foundry("forge"), "script", "script/DeployLocal.s.sol:DeployLocal",
                 "--rpc-url", url, "--broadcast", "--non-interactive", "--color", "never"],
                cwd=source, env={**env, "PRIVATE_KEY": poster.key.to_0x_hex()},
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
            require(run.returncode == 0, "DeployLocal failed. Check Forge and solc 0.8.26.")
            labels = dict(re.findall(r"^\s*(USDC|ESCROW|FEE_RECIPIENT)\s+(0x[a-fA-F0-9]{40})", run.stdout, re.M))
            token, escrow = labels["USDC"], labels["ESCROW"]
            require(all(rpc("eth_getCode", [a, "latest"]) != "0x" for a in (token, escrow)),
                    "Deployment had no code")
            mint = "0x" + keccak(text="mint(address,uint256)")[:4].hex() + poster.address[2:].zfill(64)
            tx = rpc("eth_sendTransaction", [{"from": rpc("eth_accounts")[0], "to": token,
                                              "data": mint + f"{1_000_000:064x}"}])
            for _ in range(100):
                receipt = rpc("eth_getTransactionReceipt", [tx])
                if receipt is not None:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("Timed out waiting for the mock mint receipt")
            require(int(receipt["status"], 16) == 1, "Mock mint failed")
            yield dict(rpc_url=url, escrow=escrow, usdc=token), poster, worker, labels["FEE_RECIPIENT"], rpc
        finally:
            if node.poll() is None:
                node.terminate()
            node.wait(timeout=10)
