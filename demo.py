"""Two Strands agents handle a small work order with the real SIC MCP server."""

import argparse
import json
from statistics import median

from eth_utils import keccak
from strands import Agent
from strands.models.model import Model

from local_chain import chain, prepare, require
from sic_strands import result, sic_tools

SPEC = '{"job":"median latency in ms, ignore timeouts","samples":[18,31,null,24,11,20]}'
PRICE = 731_299  # mock USDC, 6 decimals


class DirectTools(Model):
    """No provider, model credentials, or network inference in the demo."""

    def get_config(self):
        return {"model_id": "local-direct-tools"}

    def update_config(self, **kwargs):
        raise RuntimeError("Model disabled")

    def stream(self, *args, **kwargs):
        raise RuntimeError("Use the direct tool interface")

    structured_output = stream


def digest(text):
    return "0x" + keccak(text=text).hex()


def balances(rpc, token, addresses):
    def read(holder):
        call = {"to": token, "data": "0x70a08231" + holder[2:].zfill(64)}
        return int(rpc("eth_call", [call, "latest"]), 16)
    return tuple(read(holder) for holder in addresses)


def verify_delivery(task, worker, delivery):
    require(task["statusName"] == "Submitted" and task["worker"].lower() == worker.lower(),
            "Wrong lifecycle or worker")
    require(task["specHash"] == digest(SPEC) and int(task["amount"]) == PRICE, "Wrong work order")
    require(task["resultHash"] == digest(delivery), "Delivery bytes do not match")
    require(json.loads(delivery) == {"median_ms": 20, "used": 5}, "Incorrect answer")


def verify_acceptance(receipt, escrow, task_id, worker, net, fee):
    require(int(receipt["status"], 16) == 1, "Transaction failed")
    topic = digest("TaskAccepted(uint256,address,uint256,uint256)")
    matches = [log for log in receipt["logs"] if log["address"].lower() == escrow.lower()
               and log["topics"] and log["topics"][0] == topic]
    require(len(matches) == 1, "Missing or ambiguous acceptance event")
    event = matches[0]
    require(event["topics"][1:] == [f"0x{int(task_id):064x}", "0x" + worker[2:].lower().zfill(64)]
            and event["data"] == f"0x{net:064x}{fee:064x}", "Wrong task, worker or split")


def run(settings, poster, worker, treasury, rpc):
    escrow, token = settings["escrow"], settings["usdc"]
    holders = [poster.address, worker.address, treasury, escrow]
    before = balances(rpc, token, holders)
    require(before == (1_000_000, 0, 0, 0), "Expected a fresh test chain")
    print("Local Anvil 31337 | DeployLocal | MockUSDC | units = 0.000001")
    with sic_tools(role="poster", **settings) as tools:
        visitor = Agent(name="reader", model=DirectTools(), tools=tools, callback_handler=None)
        cfg = result(visitor.tool.sic_config())
        require(not cfg["writesEnabled"] and not cfg["signer"], "Reader should have no signer")
        print("Reader |", ", ".join(sorted(t.tool_name for t in tools)))

    def connect(role, actor):
        return sic_tools(**settings, role=role, allow_writes=True, max_usdc="0.75",
                         signing_key=actor.key.to_0x_hex())

    with connect("poster", poster) as pay, connect("worker", worker) as work:
        buyer = Agent(name="buyer", tools=pay, model=DirectTools(), callback_handler=None)
        analyst = Agent(name="analyst", tools=work, model=DirectTools(), callback_handler=None)
        quote = result(buyer.tool.sic_quote(amount=str(PRICE)))
        fee, net = int(quote["fee"]), int(quote["workerNet"])
        require(fee == PRICE * 50 // 10_000 and net == PRICE - fee, "Fee mismatch")
        print(f"Quote  | amount {PRICE} | protocol {fee} | worker {net}")

        declined = buyer.tool.sic_post_task(amount="750001", inSeconds="3600", spec=SPEC)
        require(declined["status"] == "error" and result(analyst.tool.sic_list_tasks()) == [],
                "Per-task cap did not block the order")
        print("Guard  | 750001 refused above 750000 limit | no task created")

        posted = result(buyer.tool.sic_post_task(amount=str(PRICE), inSeconds="3600", spec=SPEC))
        task_id = posted["taskId"]
        board = result(analyst.tool.sic_list_tasks())
        require([(t["id"], t["status"]) for t in board] == [(task_id, "Open")], "Wrong listing")

        def read():
            return result(analyst.tool.sic_read_task(taskId=task_id))

        task = read()
        require(task["specHash"] == digest(SPEC) and int(task["amount"]) == PRICE
                and task["poster"].lower() == poster.address.lower(), "Wrong poster or terms")
        locked = balances(rpc, token, holders)
        require(locked == (before[0] - PRICE, 0, 0, PRICE), "Escrow not funded")
        print(f"Buyer  | posted #{task_id} | open | locked {locked[3]}")

        claimed = result(analyst.tool.sic_claim(taskId=task_id))
        require(claimed["status"] == "Assigned" and read()["worker"].lower() == worker.address.lower(),
                "Wrong assignment")
        print("Worker | claimed | assigned to the analyst")
        samples = [n for n in json.loads(SPEC)["samples"] if n is not None]
        delivery = json.dumps({"median_ms": median(samples), "used": len(samples)},
                              separators=(",", ":"))
        result(analyst.tool.sic_submit(taskId=task_id, result=delivery))
        review = result(buyer.tool.sic_read_task(taskId=task_id))
        print(f"Worker | submitted {delivery}")
        try:
            verify_delivery(review, worker.address, delivery + " ")
        except RuntimeError as exc:
            require(str(exc) == "Delivery bytes do not match", "Unexpected refusal")
            require(balances(rpc, token, holders) == locked, "Funds moved before acceptance")
            print("Guard  | extra trailing space rejected | funds still locked")
        else:
            raise RuntimeError("Corrupt delivery accepted")
        verify_delivery(review, worker.address, delivery)
        accepted = result(buyer.tool.sic_accept(taskId=task_id))
        require(accepted["status"] == "Accepted" and read()["statusName"] == "Accepted",
                "Acceptance not confirmed")
        after = balances(rpc, token, holders)
        expected = (before[0] - PRICE, net, fee, 0)
        require(after == expected and sum(after) == sum(before), "Token flow mismatch")
        receipt = rpc("eth_getTransactionReceipt", [accepted["tx"]])
        verify_acceptance(receipt, escrow, task_id, worker.address, net, fee)
        print("Buyer  | accepted | exact bytes, answer and TaskAccepted event verified")
        print(f"Paid   | buyer {after[0]-before[0]} | worker +{after[1]} | fees +{after[2]} | locked {after[3]}")

        second = result(buyer.tool.sic_post_task(amount="120003", inSeconds="3600",
                        spec="Report the next sample batch", worker=worker.address))
        assigned = result(analyst.tool.sic_read_task(taskId=second["taskId"]))
        require(assigned["statusName"] == "Assigned" and assigned["worker"].lower() == worker.address.lower()
                and balances(rpc, token, holders)[3] == 120_003, "Assignment failed")
        # The MCP server uses wall time for the deadline. Anvil's clock can lag it.
        deadline = int(assigned["deadline"])
        rpc("evm_setNextBlockTimestamp", [deadline + 1])
        rpc("evm_mine")
        require(int(rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16) > deadline,
                "Local block has not passed the refund deadline")
        refund = result(buyer.tool.sic_refund(taskId=second["taskId"]))
        require(refund["status"] == "Refunded" and balances(rpc, token, holders) == after,
                "Refund changed either the fee or the worker payout")
        print(f"Expiry | assigned #{second['taskId']} | no result | refunded 120003 | additional fees 0")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-write", action="store_true", required=True,
                        help="Deploy and transact with test tokens in a new local Anvil process")
    parser.parse_args()
    with chain(prepare()) as context:
        run(*context)
