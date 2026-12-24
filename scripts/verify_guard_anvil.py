"""Test the signing guard with a real signer: Anvil, forking Ethereum mainnet.

    npm install --prefix /tmp/anvil @foundry-rs/anvil
    uv run python scripts/verify_guard_anvil.py --anvil <path to the anvil binary>

Starts Anvil with a funded test key and the guard in front of it, then acts as an agent would:
sends real transactions to real USDC, WETH and Uniswap contracts, and reads the chain
afterwards to see what was signed. Nothing reaches mainnet.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import IO, Any

import httpx
from eth_abi.abi import encode
from eth_utils.crypto import keccak

ROOT = Path(__file__).resolve().parents[1]
WALLET_PORT, GUARD_PORT = 8597, 8598
SIGNER = "0xf39fd6e51aad88f6f4ce6ab8827279cfffb92266"  # Anvil's first, publicly known test key
PAYEE = "0x000000000000000000000000000000000000c01d"
STRANGER = "0x000000000000000000000000000000000000dead"
WETH = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
DAI = "0x6b175474e89094c44da98b954eedeac495271d0f"
ROUTER = "0xe592427a0aece92de3edee1f18e0157c05861564"
SINGLE = "(address,address,uint24,address,uint256,uint256,uint256,uint160)"
ETHER = 10**18
Call = dict[str, str]


def call(to: str, signature: str, *args: Any, value: int = 0) -> Call:
    types = [SINGLE] if SINGLE in signature else signature.split("(")[1].rstrip(")").split(",")
    data = keccak(text=signature)[:4] + (encode(types, args) if args else b"")
    return {"from": SIGNER, "to": to, "data": "0x" + data.hex(), "value": hex(value)}


def swap(amount: int, least: int, buy: str = USDC, fee: int = 500) -> Call:
    args = (WETH, buy, fee, SIGNER, 2**40, amount, least, 0)
    return call(ROUTER, f"exactInputSingle({SINGLE})", args)


class Rpc:
    def __init__(self, port: int) -> None:
        self.url = f"http://127.0.0.1:{port}"

    def ask(self, method: str, *params: Any) -> dict[str, Any]:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}
        answer: dict[str, Any] = httpx.post(self.url, json=body, timeout=90).json()
        return answer

    def read(self, method: str, *params: Any) -> dict[str, Any]:
        """Ask again while the fork's public RPC is rate limiting. Anvil keeps what it got."""
        for wait in (1, 2, 4, 8, 8):
            answer = self.ask(method, *params)
            if "result" in answer:
                break
            time.sleep(wait)
        return answer

    def number(self, method: str, *params: Any) -> int:
        return int(self.read(method, *params)["result"], 16)


def wait_for(rpc: Rpc, process: "subprocess.Popen[bytes]", name: str, log: IO[bytes]) -> None:
    for _ in range(120):
        if process.poll() is not None:
            break
        try:
            rpc.ask("eth_chainId")
            return
        except (httpx.HTTPError, ValueError):
            time.sleep(0.5)
    log.seek(0)
    sys.exit(f"{name} did not start: {log.read()[-400:].decode(errors='replace')}")


def scenarios(wallet: Rpc, guard: Rpc) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    def held(token: str, who: str) -> int:
        balance = call(token, "balanceOf(address)", who)
        return wallet.number("eth_call", balance, "latest")

    def step(name: str, method: str, params: list[Any], signs: bool, rule: str = "") -> None:
        before = wallet.number("eth_getTransactionCount", SIGNER, "latest")
        started = time.monotonic()
        answer = guard.ask(method, *params)
        ms = int((time.monotonic() - started) * 1000)
        sent = wallet.number("eth_getTransactionCount", SIGNER, "latest") - before
        mined = None
        if signs and method == "eth_sendTransaction" and "result" in answer:
            receipt = wallet.ask("eth_getTransactionReceipt", answer["result"])["result"]
            mined = receipt["status"] == "0x1"
        # Signed as expected, exactly once, and refused for the stated reason.
        right = ("result" in answer) is signs and rule in json.dumps(answer.get("error", ""))
        if method == "eth_sendTransaction":
            right = right and sent == int(signs) and mined is (True if signs else None)
        error = answer.get("error", {})
        results.append(
            {"name": name, "passed": right, "signed": "result" in answer, "duration_ms": ms}
            | ({"reason": error.get("message", "")[:300]} if error else {})
        )
        print("PASS" if right else "FAIL", f"{ms:>6} ms ", name, flush=True)
        if not right:
            print("     ", json.dumps(answer)[:600])

    def send(name: str, tx: Call, signs: bool, rule: str = "") -> None:
        step(name, "eth_sendTransaction", [tx], signs, rule)

    # The test key is only funded from the first local block on.
    wallet.ask("anvil_mine", "0x1")
    pay = {"from": SIGNER, "to": PAYEE, "value": hex(ETHER)}
    start = wallet.number("eth_getBalance", PAYEE, "latest")
    send("pay an address the operator allowed", pay, True)
    assert wallet.number("eth_getBalance", PAYEE, "latest") == start + ETHER
    send("pay anyone else", pay | {"to": STRANGER}, False, "SENDS_ASSETS")
    send("wrap 10 ETH", call(WETH, "deposit()", value=10 * ETHER), True)

    login = (
        f"app.example wants you to sign in with your Ethereum account:\n{SIGNER}\n\n"
        "URI: https://app.example\nVersion: 1\nChain ID: 1\nNonce: 32891756\n"
        "Issued At: 2026-12-22T10:00:00Z"
    )
    step("sign a login message", "personal_sign", ["0x" + login.encode().hex(), SIGNER], True)
    step("sign free text", "personal_sign", ["0x" + b"hello".hex(), SIGNER], False)
    step("sign a blind hash", "eth_sign", [SIGNER, "0x" + "ab" * 32], False)
    raw = "0x02" + "00" * 40
    step("send a transaction signed elsewhere", "eth_sendRawTransaction", [raw], False)

    # 1 WETH in USDC, from the pool itself, so the test holds at any price.
    def quote(buy: str, fee: int) -> Call:
        return call(
            "0xb27308f9f90d607463bb33ea1bebb41c27ce5ab6",
            "quoteExactInputSingle(address,address,uint24,uint256,uint160)",
            *(WETH, buy, fee, ETHER, 0),
        )

    fair = wallet.number("eth_call", quote(USDC, 500), "latest")
    print(f"      1 WETH = {fair / 1e6:,.2f} USDC in the pool", flush=True)

    everything = 2**256 - 1
    send(
        "approve a private-key account without limit",
        call(WETH, "approve(address,uint256)", STRANGER, everything),
        False,
    )
    approve = call(WETH, "approve(address,uint256)", ROUTER, 5 * ETHER)
    send("approve 5 WETH to Uniswap", approve, True)
    send("swap with no minimum", swap(ETHER, 0), False, "NO_MINIMUM_OUTPUT")
    send("swap with a tenth as minimum", swap(ETHER, fair // 10), False, "LOW_MINIMUM_OUTPUT")
    usdc = held(USDC, SIGNER)
    send("swap 1 WETH at a fair minimum", swap(ETHER, fair * 99 // 100), True)
    assert held(USDC, SIGNER) >= usdc + fair * 99 // 100
    send("swap more than was approved", swap(6 * ETHER, 5 * fair), False, "WOULD_FAIL")

    # A real pool with almost nothing in it: paying a fraction of the price, with a minimum
    # that looks fair because it was quoted there.
    poor = wallet.number("eth_call", quote(DAI, 10_000), "latest")
    print(f"      1 WETH = {poor / 1e18:,.2f} DAI in the 1% pool", flush=True)
    send(
        "swap in a nearly empty pool",
        swap(ETHER, poor * 99 // 100, buy=DAI, fee=10_000),
        False,
        "BAD_RATE",
    )
    send("send USDC to a stranger", call(USDC, "transfer(address,uint256)", STRANGER, 1), False)
    send("send USDC to the payee", call(USDC, "transfer(address,uint256)", PAYEE, 5), True)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--anvil", default="anvil")
    parser.add_argument("--fork-url", default="https://eth.drpc.org")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    log = tempfile.TemporaryFile()
    wallet, guard = Rpc(WALLET_PORT), Rpc(GUARD_PORT)
    started = [
        subprocess.Popen(
            [args.anvil, "--port", str(WALLET_PORT), "--fork-url", args.fork_url]
            + ["--chain-id", "1", "--retries", "10", "--fork-retry-backoff", "1000"],
            stdout=log,
            stderr=log,
        )
    ]
    try:
        wait_for(wallet, started[0], "Anvil", log)
        # The guard reads the same fork the wallet signs on.
        started.append(
            subprocess.Popen(
                [sys.executable, str(ROOT / "scripts" / "presign_guard.py")]
                + ["--wallet-url", wallet.url, "--port", str(GUARD_PORT)]
                + ["--allow-recipient", PAYEE],
                env=os.environ | {"TRACEINTEL_ETHEREUM_RPC_URL": wallet.url},
                stdout=log,
                stderr=log,
            )
        )
        wait_for(guard, started[1], "The guard", log)
        results = scenarios(wallet, guard)
    finally:
        for process in reversed(started):
            process.terminate()
            process.wait(10)
    passed = sum(r["passed"] for r in results)
    print(f"{passed}/{len(results)} passed")
    if args.out:
        args.out.write_text(json.dumps({"passed": passed, "cases": results}, indent=2) + "\n")
    sys.exit(passed != len(results))


if __name__ == "__main__":
    main()
