"""Run the signing guard: a JSON-RPC proxy that checks everything before a wallet signs it.

    uv run python scripts/presign_guard.py --wallet-url http://127.0.0.1:8545

Point the agent at http://127.0.0.1:8546 instead of the wallet. Blocked payloads never reach
the wallet; warnings are refused too unless --on-warn allow. Decisions are logged as JSON
lines on stderr. See docs/presign.md.
"""

import argparse
import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.blockchain.chains import chains  # noqa: E402
from app.blockchain.rpc_client import RpcClient  # noqa: E402
from app.config import Settings  # noqa: E402
from app.presign.guard import Guard, Policy, create_guard_app  # noqa: E402
from app.presign.intents import ADDRESS, Decoded  # noqa: E402
from app.presign.report import PresignReport  # noqa: E402
from app.presign.service import check  # noqa: E402


def address(value: str) -> str:
    if not ADDRESS.fullmatch(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not an address")
    return value.lower()


async def wallet_chain(client: httpx.AsyncClient, url: str) -> int:
    response = await client.post(
        url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}
    )
    return int(response.json()["result"], 16)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--wallet-url", required=True, help="The signer's JSON-RPC endpoint.")
    parser.add_argument("--chain", choices=("ethereum", "monad"), default="ethereum")
    parser.add_argument("--port", type=int, default=8546)
    parser.add_argument("--on-warn", choices=("deny", "allow"), default="deny")
    parser.add_argument(
        "--allow-recipient",
        type=address,
        action="append",
        default=[],
        help="An address the wallet may pay. Repeatable.",
    )
    parser.add_argument(
        "--max-fee-eth",
        type=Decimal,
        default=Decimal("0.1"),
        help="The most one transaction may pay in gas.",
    )
    args = parser.parse_args()
    settings = Settings()
    chain = chains(settings)[args.chain]

    async with (
        httpx.AsyncClient(timeout=settings.rpc_timeout_seconds) as reads,
        # A wallet may wait for a person to confirm.
        httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10)) as wallet,
    ):
        try:
            found = await wallet_chain(wallet, args.wallet_url)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            sys.exit("The wallet did not answer eth_chainId.")
        if found != chain.chain_id:
            sys.exit(
                f"The wallet is on chain {found}, but --chain {args.chain} is {chain.chain_id}."
            )
        rpc = RpcClient(reads, chain.rpc_url.get_secret_value())

        async def run(decoded: Decoded, payload: dict[str, Any]) -> PresignReport:
            return await check(chain, rpc, decoded, payload, settings=settings)

        guard = Guard(
            client=wallet,
            wallet_url=args.wallet_url,
            policy=Policy(
                chain.chain_id,
                args.on_warn,
                frozenset(args.allow_recipient),
                int(args.max_fee_eth * 10**18),
            ),
            check=run,
            audit=lambda entry: print(json.dumps(entry), file=sys.stderr, flush=True),
        )
        config = uvicorn.Config(
            create_guard_app(guard), host="127.0.0.1", port=args.port, log_level="warning"
        )
        print(f"Guard on http://127.0.0.1:{args.port} -> {args.wallet_url}", file=sys.stderr)
        await uvicorn.Server(config).serve()


if __name__ == "__main__":
    asyncio.run(main())
