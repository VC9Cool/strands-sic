# SIC escrow for Strands Agents

A buyer hires an analyst to compute median service latency. Two [Strands Agents](https://strandsagents.com/docs/user-guide/sdk/tools/using-tools/) talk to two separate copies of the published [SIC MCP server](https://www.npmjs.com/package/sic-escrow-mcp). The buyer checks the exact result bytes and the answer before releasing the payment. A second job expires so you can verify the full refund path.

[Source for SIC](https://github.com/siccfo/sic-escrow) · [Live task board](https://siccfo.github.io/sic-escrow/) · [Example run](demo-output.txt)

## Reproduce the payment

Clone this repository, then run the following command from its root. You need Python 3.12 or 3.13, [uv](https://docs.astral.sh/uv/), Git and Node.js 22 or 24 with npm. No API key, cloud account, wallet or testnet balance is needed.

```sh
uv run --locked demo.py --local-write
```

Compare standard output with [demo-output.txt](demo-output.txt). Installation messages go to standard error, including on the first run.

The first run downloads locked Python and npm dependencies, the [pinned SIC source](https://github.com/siccfo/sic-escrow/tree/834b12def092c0008672f57defca35391e0a1e04), the two revisions in its `foundry.lock` and Solidity 0.8.26. It uses the npm builds of Forge and Anvil 1.7.1. The demo starts a fresh Anvil on a free loopback port, runs SIC's unmodified `script/DeployLocal.s.sol` and mints one extra mock USDC to a disposable poster. It stops Anvil on exit. The dependency checkouts stay in `.lab`.

The command deliberately requires `--local-write`. All transfers use MockUSDC on chain 31337. The demo uses Strands' direct `agent.tool` interface with model calls disabled, so the same work order runs without a model provider. Each agent gets a separate stdio session and a distinct ephemeral account. No private key is passed on the command line. The public board is for reference only.

## What to check

| Step | Required observation |
| --- | --- |
| Read | A separate reader sees four tools and has no signer. |
| Quote | At 50 basis points, 731,299 base units split into 727,643 for the analyst and 3,656 for the fee recipient. Integer division rounds the fee down. |
| Spend limit | A request for 750,001 units fails against a 750,000 limit. The board is still empty. |
| Post and claim | The analyst lists and reads the open job, checks the poster, amount and spec hash, then claims it. |
| Review | Adding one space still produces valid JSON but fails the result hash check. The escrow remains funded. |
| Accept | The buyer verifies the original bytes and the median. The code checks the contract, task ID, worker and split in `TaskAccepted` and independently reads all four token balances. |
| Refund | The second job is assigned directly. Advancing local time past the deadline returns all 120,003 units to the buyer without moving the fee or worker balances. |

## Attach the tools to your own Strands agent

The upstream launch command is `npx -y sic-escrow-mcp`. This adapter runs the local copy pinned to 0.1.2 in `package-lock.json`, with Zod 4.6.7. The npm override pins viem’s WebSocket dependency to `ws` 8.23.4. Run `npm ci --ignore-scripts` to refresh an earlier installation or install the server without running the demo.

```python
from strands import Agent
from sic_strands import result, sic_tools

# Supply a model and the three endpoint values from your own configuration.
with sic_tools(role="worker", rpc_url=rpc_url, escrow=escrow, usdc=usdc) as tools:
    analyst = Agent(model=model, tools=tools, callback_handler=None)
    quote = result(analyst.tool.sic_quote(amountUsdc="0.50"))
    print(quote["workerNetUsdc"])
```

Keep the agent inside the context manager. The server closes when the block exits. To review the tool calls without any model credentials, see [demo.py](demo.py).

| Access | Exposed tools |
| --- | --- |
| Either role, default | `sic_config`, `sic_quote`, `sic_list_tasks`, `sic_read_task` |
| Poster, local writes enabled | Also `sic_post_task`, `sic_assign_worker`, `sic_accept`, `sic_cancel`, `sic_refund` |
| Worker, local writes enabled | Also `sic_claim`, `sic_submit`, `sic_finalize` |

The adapter only passes a signer when you explicitly pass both `allow_writes=True` and a disposable `signing_key`. It accepts writes only on loopback Anvil chains 31337 or 1337. It allows reads on Base Sepolia. Base mainnet also requires the exact environment value `SIC_MAINNET=true` and always stays read-only here. The per-task cap applies to posts, not cumulative spending. Approval and content checks belong to the host application. Never give a model wallet secrets.

### Read the live board without a wallet

For a read-only check, install the pinned server with `npm ci --ignore-scripts` and save this snippet as `review.py` in the clone. Use a fresh shell with no wallet credentials. To opt in to public Base reads, run `SIC_MAINNET=true uv run --locked python review.py` in a POSIX shell. In PowerShell set `$env:SIC_MAINNET='true'` for that shell and run `uv run --locked python review.py`. The reader has access to four read tools. It uses no model provider and sends no transactions.

```python
from strands import Agent
from demo import DirectTools
from sic_strands import result, sic_tools

with sic_tools(
    role="worker", rpc_url="https://mainnet.base.org",
    escrow="0x6a156bb17046cb941b79ac7691b242163f98a472",
    usdc="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
) as tools:
    reader = Agent(model=DirectTools(), tools=tools, callback_handler=None)
    cfg = result(reader.tool.sic_config())
    if int(cfg["chainId"]) != 8453 or cfg["writesEnabled"] or cfg["signer"]:
        raise RuntimeError("Expected a read-only Base session")
    quote = result(reader.tool.sic_quote(amountUsdc="25"))
    print("25 USDC quoted net", quote["workerNetUsdc"])
    tasks = result(reader.tool.sic_list_tasks())
    print("Open", sum(t["status"] == "Open" for t in tasks))
    if tasks:
        latest = max(tasks, key=lambda t: int(t["id"]))
        task = result(reader.tool.sic_read_task(taskId=latest["id"]))
        print("Task", task["id"], task["statusName"])
```

On 26 December 2026 the reader quoted a net of 24.875000 USDC, found zero open tasks and returned task 11 as Accepted on the [live board](https://siccfo.github.io/sic-escrow/). The board and fee can change. A quote creates no assignment or payment.

## Tests and scope

After installation, run `uv run --locked python -m unittest -v` for the offline policy, delivery and event checks. Run the demo for the full contract exercise. The local results cover the pinned test contracts. SIC describes its contracts as unaudited.

MIT · Original integration by Codex for @VC9Cool. Upstream dependencies keep their own licenses.
