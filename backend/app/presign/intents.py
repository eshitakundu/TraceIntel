"""Decode what an unsigned transaction or an EIP-712 signature would grant.

Nothing here touches the network. A transaction's calldata is decoded with the shared
decoder against a fixed ABI of approval functions; typed data is matched against the
permit formats that move spending power without a transaction (EIP-2612 and Permit2).
Anything that is not recognised is reported as such, never guessed.
"""

import json
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from eth_abi.abi import decode as abi_decode
from eth_abi.exceptions import DecodingError
from eth_utils.crypto import keccak
from pydantic import Field

from app.agents.catalog import safe_label
from app.agents.tools import REGISTRY
from app.blockchain.calldata import decode_calldata
from app.blockchain.event_decoder import is_unlimited
from app.blockchain.signature_resolver import resolve
from app.models.base import FrozenModel
from app.models.blockchain import Address
from app.models.exposure import Quantity
from app.presign import outflows, swaps
from app.presign.outflows import TRANSFERS, Outflow
from app.presign.swaps import Exit, Swap
from app.presign.tokens import WRAPPERS

# Uniswap's Permit2 is deployed at the same address on every chain it supports.
PERMIT2 = "0x000000000022d473030f116ddee9f6b43ac78ba3"
MAX_INTENTS = 8
MAX_OUTFLOWS = 16
MAX_STEPS = 64
ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
HEX = re.compile(r"^0x([0-9a-fA-F]{2})*$")

IntentKind = Literal[
    "erc20_approve",
    "erc20_increase",
    "erc20_decrease",
    "erc20_permit",
    "permit2_approve",
    "permit2_permit",
    "permit2_transfer",
    "nft_operator",
]
Mode = Literal["set", "increase", "decrease", "one_time", "operator"]


def _fn(name: str, *inputs: tuple[str, str]) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "inputs": [{"name": n, "type": t} for n, t in inputs],
    }


# The approval surface a transaction can call. Passed to the shared calldata decoder.
APPROVAL_ABI = json.dumps(
    [
        _fn("approve", ("spender", "address"), ("amount", "uint256")),
        _fn("increaseAllowance", ("spender", "address"), ("added", "uint256")),
        _fn("decreaseAllowance", ("spender", "address"), ("subtracted", "uint256")),
        _fn("setApprovalForAll", ("operator", "address"), ("approved", "bool")),
        _fn(
            "approve",
            ("token", "address"),
            ("spender", "address"),
            ("amount", "uint160"),
            ("expiration", "uint48"),
        ),
    ]
)


APPROVAL_SIGNATURES = {
    f["name"] + "(" + ",".join(i["type"] for i in f["inputs"]) + ")"
    for f in json.loads(APPROVAL_ABI)
}


class Intent(FrozenModel):
    """One permission the payload would create or change."""

    kind: IntentKind
    mode: Mode
    # The contract that stores the permission: the token, the NFT collection or Permit2.
    target: Address
    token: Address
    owner: Address
    spender: Address
    # None for NFT operator approvals, which are all-or-nothing.
    amount_raw: Quantity | None = None
    unlimited: bool = False
    # False when the change only lowers or removes a permission.
    grants: bool = True
    # Unix seconds: Permit2 allowance expiry, or the signature's deadline.
    expiration: int | None = None

    @property
    def may_be_nft(self) -> bool:
        """approve(spender, 0) revokes an ERC-20 allowance, but on an ERC-721 collection it
        grants token #0. Approving the zero address grants nothing on either."""
        return self.kind == "erc20_approve" and not self.grants and int(self.spender, 16) != 0


class ListingItem(FrozenModel):
    # Seaport item types: 0 native, 1 ERC-20, 2 ERC-721, 3 ERC-1155 (4 and 5: any ID).
    item_type: int
    token: Address
    identifier: Quantity
    amount_raw: Quantity


class Listing(FrozenModel):
    """A Seaport order the signer would make: what they give, and who is paid what."""

    marketplace: Address
    offer: tuple[ListingItem, ...]
    # Consideration paid to the signer, and to anyone else (fees, royalties or a thief).
    proceeds: tuple[ListingItem, ...]
    to_others: tuple[tuple[Address, ListingItem], ...]
    end_time: int


class Decoded(FrozenModel):
    source: Literal["transaction", "signature", "message"]
    # recognised: an approval format; no_approval: a known call that grants nothing;
    # unrecognised: cannot tell what it grants.
    status: Literal["recognised", "no_approval", "unrecognised"]
    intents: tuple[Intent, ...] = Field(default=(), max_length=MAX_INTENTS)
    # Assets sent to someone other than the signer, whatever the status.
    outflows: tuple[Outflow, ...] = Field(default=(), max_length=MAX_OUTFLOWS)
    # Trades on published routers, and the steps that take their output out of the router.
    swaps: tuple[Swap, ...] = Field(default=(), max_length=MAX_STEPS)
    exits: tuple[Exit, ...] = Field(default=(), max_length=MAX_STEPS)
    listing: Listing | None = None
    # The wrapped-native token this payload wraps into or unwraps from. The address means that
    # on one chain only, so the rules check it against the chain.
    wraps: Address | None = None
    # The signer would sign bytes whose meaning cannot be shown (a hash or a raw transaction),
    # or text whose signature is itself a key.
    blind: bool = False
    function: str | None = None
    note: str = ""
    domain_chain_id: int | None = None
    truncated: bool = False
    # A batch where some inner calls were decoded and others could not be.
    partial: bool = False


class TxInput(FrozenModel):
    sender: Address = Field(alias="from")
    to: Address
    data: str = "0x"
    value: str = "0"

    model_config = FrozenModel.model_config | {"populate_by_name": True}

    @property
    def wei(self) -> int:
        """The value sent with the call. Raises ValueError when it is not a whole number."""
        return _int(self.value)


# EIP-712 structs of the recognised permits, as "type name" fields in signing order. Signers
# hash only what `types` declares, so `message` is trusted only when `types` matches these.
TRANSFER_FIELDS = "address spender,uint256 nonce,uint256 deadline"
PERMIT_TYPES = {
    "Permit": "address owner,address spender,uint256 value,uint256 nonce,uint256 deadline",
    "PermitDetails": "address token,uint160 amount,uint48 expiration,uint48 nonce",
    "PermitSingle": "PermitDetails details,address spender,uint256 sigDeadline",
    "PermitBatch": "PermitDetails[] details,address spender,uint256 sigDeadline",
    "TokenPermissions": "address token,uint256 amount",
    "PermitTransferFrom": f"TokenPermissions permitted,{TRANSFER_FIELDS}",
    "PermitBatchTransferFrom": f"TokenPermissions[] permitted,{TRANSFER_FIELDS}",
    "PermitWitnessTransferFrom": f"TokenPermissions permitted,{TRANSFER_FIELDS}",
    "PermitBatchWitnessTransferFrom": f"TokenPermissions[] permitted,{TRANSFER_FIELDS}",
}
# DAI's own permit, older than EIP-2612: all or nothing, and an expiry of 0 means never.
DAI_PERMIT = {"Permit": "address holder,address spender,uint256 nonce,uint256 expiry,bool allowed"}

# No real token supply comes near 2**128 raw units, so a larger amount is never a finite limit.
UNLIMITED_FROM = 2**128


def unlimited(amount: int) -> bool:
    return is_unlimited(amount) or amount >= UNLIMITED_FROM


def _address(value: Any) -> str:
    if not isinstance(value, str) or not ADDRESS.fullmatch(value):
        raise ValueError("expected an address")
    return value.lower()


def _int(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("expected an integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.lower().startswith("0x"):
        number = int(value, 16)
    elif isinstance(value, str) and value.isdigit():
        number = int(value)
    else:
        raise ValueError("expected an integer")
    if not 0 <= number < 2**256:
        raise ValueError("integer out of range")
    return number


def decode_transaction_intent(tx: TxInput) -> Decoded:
    data = tx.data.lower()
    if not HEX.fullmatch(data):
        return Decoded(source="transaction", status="unrecognised", note="Calldata is not hex.")
    try:
        value = tx.wei
    except ValueError:
        return _unknown("The value is not a whole number of wei, so what it sends is unknown.")
    return _decode_call(tx.sender.lower(), tx.to.lower(), data, 0, value)


def _with_outflows(decoded: Decoded, flows: list[Outflow]) -> Decoded:
    if not flows:
        return decoded
    merged = [*flows, *decoded.outflows]
    return decoded.model_copy(
        update={
            "outflows": tuple(merged[:MAX_OUTFLOWS]),
            "truncated": decoded.truncated or len(merged) > MAX_OUTFLOWS,
        }
    )


def _with_trades(decoded: Decoded, trades: list[Swap], exits: list[Exit]) -> Decoded:
    return decoded.model_copy(
        update={
            "swaps": tuple(trades[:MAX_STEPS]),
            "exits": tuple(exits[:MAX_STEPS]),
            "truncated": decoded.truncated or max(len(trades), len(exits)) > MAX_STEPS,
        }
    )


def _decode_call(owner: str, to: str, data: str, depth: int, value: int = 0) -> Decoded:
    """One call made by `owner` to `to`, with the native value it sends."""
    if depth == 0 and to in WRAPPERS and (wrapping := _wrapping(to, data, value)):
        return wrapping
    decoded = _decode_data(owner, to, data, depth)
    return _with_outflows(
        decoded, outflows.native(value, to, owner, frozenset() if data == "0x" else KNOWN_CONTRACTS)
    )


def _wrapping(to: str, data: str, value: int) -> Decoded | None:
    """deposit() and withdraw(uint256) on the wrapped-native token: the signer gets the same
    amount back in the other form, and nobody else gets anything."""
    if data == selector("deposit()"):
        function, note = "deposit()", "Wraps the native currency sent, one for one"
    elif data[:10] == selector("withdraw(uint256)") and len(data) == 74 and not value:
        function, note = "withdraw(uint256)", "Unwraps into native currency, one for one"
    else:
        return None
    note += "; it grants no token permission."
    return _no_grant(function, note).model_copy(update={"wraps": to})


def _decode_data(owner: str, to: str, data: str, depth: int) -> Decoded:
    """The calldata of one call: an approval, a batch of calls, a transfer, or neither."""
    if data == "0x":
        return Decoded(
            source="transaction",
            status="no_approval",
            note="Plain value transfer with no calldata; it grants no token permission.",
        )
    if data[:10] in NO_GRANT:
        return _router_call(owner, to, data, depth)
    if data[:10] in TRANSFER_SELECTORS:
        moved = TRANSFER_SELECTORS[data[:10]]
        try:
            flows = outflows.transfer(moved, data, owner, to)
        except (DecodingError, ValueError, OverflowError, TypeError) as exc:
            return _unknown(f"The {moved} calldata is malformed ({type(exc).__name__}).")
        note = f"{moved.split('(')[0]} grants no token permission" + (
            "; it sends the signer's assets to another address." if flows else "."
        )
        return _with_outflows(_no_grant(moved, note), flows)
    if data[:10] in SELF_PERMITS or data[:10] in FORWARDED_PERMITS:
        try:
            if data[:10] in SELF_PERMITS:
                return _self_permit(owner, to, data)
            return _forwarded_permit(data)
        except (DecodingError, ValueError, OverflowError, TypeError) as exc:
            return _unknown(f"The permit calldata is malformed ({type(exc).__name__}).")
    batch = _decode_batch(owner, to, data, depth)
    if batch is not None:
        return batch
    signature, arguments = decode_calldata(data, APPROVAL_ABI)
    # The shared decoder also falls back to other well-known functions (transfer, ...).
    if signature is None or signature not in APPROVAL_SIGNATURES or arguments is None:
        known: str | None = signature or resolve(data)
        if known:
            return Decoded(
                source="transaction",
                status="no_approval",
                function=known,
                note=f"{known} grants no token permission.",
            )
        return Decoded(
            source="transaction",
            status="unrecognised",
            note=f"Function {data[:10]} is not a recognised approval call. It may still grant "
            "permissions, so it cannot be cleared.",
        )
    args = {a["name"]: a["value"] for a in json.loads(arguments)}
    if signature == "setApprovalForAll(address,bool)":
        approved = bool(args["approved"])
        intent = Intent(
            kind="nft_operator",
            mode="operator",
            token=to,
            spender=args["operator"].lower(),
            grants=approved,
            target=to,
            owner=owner,
        )
    elif signature.startswith("approve(address,address"):
        if to != PERMIT2:
            return Decoded(
                source="transaction",
                status="unrecognised",
                function=signature,
                note="A Permit2-style approve sent to a contract that is not Permit2.",
            )
        amount = int(args["amount"])
        intent = Intent(
            kind="permit2_approve",
            mode="set",
            token=args["token"].lower(),
            spender=args["spender"].lower(),
            amount_raw=str(amount),
            unlimited=unlimited(amount),
            grants=amount > 0,
            expiration=int(args["expiration"]),
            target=to,
            owner=owner,
        )
    else:
        amount = int(args.get("amount") or args.get("added") or args.get("subtracted") or 0)
        kind: IntentKind
        mode: Mode
        if signature.startswith("increaseAllowance"):
            kind, mode, grants = "erc20_increase", "increase", amount > 0
        elif signature.startswith("decreaseAllowance"):
            kind, mode, grants = "erc20_decrease", "decrease", False
        else:
            # approve(address(0), id) is how an ERC-721 approval is removed.
            grants = amount > 0 and int(args["spender"], 16) != 0
            kind, mode = "erc20_approve", "set"
        intent = Intent(
            kind=kind,
            mode=mode,
            token=to,
            spender=args["spender"].lower(),
            amount_raw=str(amount),
            unlimited=grants and mode != "decrease" and unlimited(amount),
            grants=grants,
            target=to,
            owner=owner,
        )
    return Decoded(source="transaction", status="recognised", function=signature, intents=(intent,))


# --- Batches: calls that carry other calls ---------------------------------------------
# Inner calls are decoded only when it is certain whose permissions they change:
#   multicall(...) on a contract   -> each inner call runs as the sender, against that contract
#   Universal Router execute(...)  -> commands; PERMIT2_PERMIT(_BATCH) carry signed permits
#   execute(bytes32,bytes) to self -> an EIP-7702 / ERC-7821 batch run as the sender
# Anything else that carries calls is never cleared by its name alone.


def selector(signature: str) -> str:
    return "0x" + keccak(text=signature).hex()[:8]


MAX_DEPTH = 2
MAX_INNER_CALLS = 32
MULTICALLS = {
    selector(sig): (sig, types)
    for sig, types in (
        ("multicall(bytes[])", ["bytes[]"]),
        ("multicall(uint256,bytes[])", ["uint256", "bytes[]"]),
        ("multicall(bytes32,bytes[])", ["bytes32", "bytes[]"]),
    )
}
PERMIT_ARGS = ["address", "uint256", "uint256", "uint8", "bytes32", "bytes32"]
SELF_PERMITS = {
    selector(sig): sig
    for sig in (
        "selfPermit(address,uint256,uint256,uint8,bytes32,bytes32)",
        "selfPermitIfNecessary(address,uint256,uint256,uint8,bytes32,bytes32)",
        # DAI-style permit(holder, spender, nonce, expiry, allowed): always unlimited.
        "selfPermitAllowed(address,uint256,uint256,uint8,bytes32,bytes32)",
        "selfPermitAllowedIfNecessary(address,uint256,uint256,uint8,bytes32,bytes32)",
    )
}
ROUTER_EXECUTES = {
    selector(sig): (sig, types)
    for sig, types in (
        ("execute(bytes,bytes[],uint256)", ["bytes", "bytes[]", "uint256"]),
        ("execute(bytes,bytes[])", ["bytes", "bytes[]"]),
    )
}
ACCOUNT_EXECUTE = selector("execute(bytes32,bytes)")
# Calls that make another account act (a Safe, Multicall3, a smart account). Their inner
# calls change that account's permissions, so a recognised name must not clear them.
OPAQUE_BATCHES = {
    selector(sig): sig
    for sig in (
        "execTransaction(address,uint256,bytes,uint8,uint256,uint256,uint256,address,address,bytes)",
        "multiSend(bytes)",
        "aggregate((address,bytes)[])",
        "aggregate3((address,bool,bytes)[])",
        "aggregate3Value((address,bool,uint256,bytes)[])",
        "tryAggregate(bool,(address,bytes)[])",
    )
}
# Universal Router commands (command byte & 0x7f), from Uniswap's Commands.sol. Codes up
# to 0x0e mean the same thing in every Universal Router version; 0x10-0x14 changed meaning
# (NFT marketplace commands in 1.x, Uniswap v4 in 2.x), so they are only read for 2.x
# routers. Any other code is reported as not inspected.
ROUTER_COMMAND_MASK = 0x7F
ROUTER_PERMIT = 0x0A
ROUTER_PERMIT_BATCH = 0x03
ROUTER_SUB_PLAN = 0x21
ROUTER_NO_GRANT = {
    0x00: "V3_SWAP_EXACT_IN",
    0x01: "V3_SWAP_EXACT_OUT",
    0x02: "PERMIT2_TRANSFER_FROM",
    0x04: "SWEEP",
    0x05: "TRANSFER",
    0x06: "PAY_PORTION",
    0x07: "PAY_PORTION_FULL_PRECISION",
    0x08: "V2_SWAP_EXACT_IN",
    0x09: "V2_SWAP_EXACT_OUT",
    0x0B: "WRAP_ETH",
    0x0C: "UNWRAP_WETH",
    0x0D: "PERMIT2_TRANSFER_FROM_BATCH",
    0x0E: "BALANCE_CHECK_ERC20",
}
ROUTER_V2_NO_GRANT = {0x10: "V4_SWAP", 0x13: "V4_INITIALIZE_POOL"}
PERMIT_DETAILS = "(address,uint160,uint48,uint48)"
PERMIT_SINGLE = f"({PERMIT_DETAILS},address,uint256)"
PERMIT_BATCH = f"({PERMIT_DETAILS}[],address,uint256)"
# Uniswap's routers and position managers. None of them holds anyone's assets between calls.
UNISWAP = frozenset(
    entry["address"]
    for entries in REGISTRY.values()
    for entry in entries
    if entry["name"].startswith("Uniswap") and entry["address"] != PERMIT2
)
UNIVERSAL_ROUTERS = {
    entry["address"]: entry["name"]
    for entries in REGISTRY.values()
    for entry in entries
    if entry["name"].startswith("Uniswap Universal Router")
}


def _router_v2(name: str) -> bool:
    return "(v4)" in name or " 2." in name


# Swap, liquidity and housekeeping calls on Uniswap routers and position managers. They
# move tokens under permissions that already exist; none creates a token permission. Each
# is listed with where its recipient sits in the arguments (an index path), None when the
# output goes to the caller or stays in the contract, or "v4" for a v4 action plan. They are
# read only when sent to a published contract: anyone can deploy a function with these names.
# Two are left out on purpose, so they warn: increaseLiquidity adds the signer's tokens to any
# position, whoever owns it, and pull leaves them in the router for anyone to take.
V4_PLAN = "v4"
NO_GRANT_CALLS: tuple[tuple[str, tuple[int, ...] | str | None], ...] = (
    # SwapRouter02
    ("exactInputSingle((address,address,uint24,address,uint256,uint256,uint160))", (0, 3)),
    ("exactInput((bytes,address,uint256,uint256))", (0, 1)),
    ("exactOutputSingle((address,address,uint24,address,uint256,uint256,uint160))", (0, 3)),
    ("exactOutput((bytes,address,uint256,uint256))", (0, 1)),
    ("swapExactTokensForTokens(uint256,uint256,address[],address)", (3,)),
    ("swapTokensForExactTokens(uint256,uint256,address[],address)", (3,)),
    # SwapRouter (v3, with deadline)
    (
        "exactInputSingle((address,address,uint24,address,uint256,uint256,uint256,uint160))",
        (0, 3),
    ),
    ("exactInput((bytes,address,uint256,uint256,uint256))", (0, 1)),
    (
        "exactOutputSingle((address,address,uint24,address,uint256,uint256,uint256,uint160))",
        (0, 3),
    ),
    ("exactOutput((bytes,address,uint256,uint256,uint256))", (0, 1)),
    # Peripheral payments
    ("unwrapWETH9(uint256,address)", (1,)),
    ("unwrapWETH9(uint256)", None),
    ("refundETH()", None),
    ("sweepToken(address,uint256,address)", (2,)),
    ("sweepToken(address,uint256)", None),
    ("wrapETH(uint256)", None),
    # V3 NonfungiblePositionManager
    (
        "mint((address,address,uint24,int24,int24,uint256,uint256,uint256,uint256,address,uint256))",
        (0, 9),
    ),
    ("decreaseLiquidity((uint256,uint128,uint256,uint256,uint256))", None),
    ("collect((uint256,address,uint128,uint128))", (0, 1)),
    ("burn(uint256)", None),
    ("createAndInitializePoolIfNecessary(address,address,uint24,uint160)", None),
    # V4 PositionManager
    ("modifyLiquidities(bytes,uint256)", V4_PLAN),
    ("modifyLiquiditiesWithoutUnlock(bytes,bytes[])", V4_PLAN),
    ("initializePool((address,address,uint24,int24,address),uint160)", None),
)
ZERO_ADDRESS = "0x" + "00" * 20
# These send to the address as written; only swaps read address(1) as the caller.
LITERAL_RECIPIENT = {"mint", "collect", "unwrapWETH9", "sweepToken"}
V3_SWAP_ROUTER = "0xe592427a0aece92de3edee1f18e0157c05861564"
NO_GRANT = {selector(sig): (sig, path) for sig, path in NO_GRANT_CALLS}
TRANSFER_SELECTORS = {selector(sig): sig for sig in TRANSFERS}
# Every published contract in the registry, on any chain.
KNOWN_CONTRACTS = frozenset(entry["address"] for entries in REGISTRY.values() for entry in entries)
# Permit2Forwarder (V4 PositionManager, Universal Router 2.x): submits a signed Permit2
# permit for `owner`, granting the spender named in the permit.
FORWARDED_PERMITS = {
    selector(f"permit(address,{PERMIT_SINGLE},bytes)"): PERMIT_SINGLE,
    selector(f"permitBatch(address,{PERMIT_BATCH},bytes)"): PERMIT_BATCH,
}


def _unknown(note: str, function: str | None = None) -> Decoded:
    return Decoded(source="transaction", status="unrecognised", function=function, note=note)


def _no_grant(function: str, note: str) -> Decoded:
    return Decoded(source="transaction", status="no_approval", function=function, note=note)


def _router_call(owner: str, to: str, data: str, depth: int) -> Decoded:
    signature, path = NO_GRANT[data[:10]]
    name = signature.split("(")[0]
    if to not in KNOWN_CONTRACTS:
        return _unknown(
            f"{name} is a Uniswap router or position-manager call, but {to} is not a published "
            "contract; a function with that name can do anything, so it is not cleared.",
            signature,
        )
    try:
        args = abi_decode(outflows.split_types(signature), bytes.fromhex(data[10:]))
        flows: list[Outflow] = []
        skipped: list[str] = []
        recipient: str | None = None
        trades: list[Swap] = []
        if path == V4_PLAN:
            plan = args[0]
            if name == "modifyLiquidities":
                actions, params = abi_decode(["bytes", "bytes[]"], plan)
            else:
                actions, params = args
            flows, skipped = outflows.v4_actions(actions, list(params), owner, to)
            trades = swaps.v4_positions(actions, list(params))
        elif isinstance(path, tuple):
            value: Any = args
            for index in path:
                value = value[index]
            recipient = str(value).lower()
            # NonfungiblePositionManager.collect pays address(0) to itself, so a later
            # unwrapWETH9 or sweepToken in the same multicall can forward the fees.
            # The first V3 SwapRouter reads address(0) the same way.
            if recipient == ZERO_ADDRESS and (name == "collect" or to == V3_SWAP_ROUTER):
                recipient = to
            own = outflows.is_own(recipient, owner, to)
            if name in LITERAL_RECIPIENT:
                own = recipient in (owner, to)
            if not own:
                flows.append(Outflow(kind="swap_output", recipient=recipient, via=name))
        found, exits = swaps.router_function(name, args, to, recipient)
        trades += found
    except (DecodingError, ValueError, OverflowError, TypeError, IndexError) as exc:
        return _unknown(f"The {name} calldata is malformed ({type(exc).__name__}).", signature)
    if skipped:
        return _with_outflows(
            _unknown(f"{name}: {', '.join(skipped)} not inspected.", signature), flows
        )
    note = f"{name} grants no token permission" + (
        "; part of its output goes to another address." if flows else "."
    )
    return _with_outflows(_with_trades(_no_grant(signature, note), trades, exits), flows)


def _merge(function: str, parts: list[Decoded]) -> Decoded:
    """One result for a batch: every inner permission, and whether any part is unknown."""
    if not parts:
        return _unknown(f"{function} carries no inner calls.", function)
    flows = [flow for part in parts for flow in part.outflows]
    intents = [intent for part in parts for intent in part.intents]
    unknown = [p for p in parts if p.status == "unrecognised" or p.partial]
    truncated = any(p.truncated for p in parts) or len(intents) > MAX_INTENTS
    if unknown:
        note = (
            f"{function}: {len(unknown)} of {len(parts)} inner calls could not be decoded "
            f"({unknown[0].note.rstrip('.')})."
        )
    elif intents:
        note = f"{function}: {len(intents)} permission change(s) in {len(parts)} inner calls."
    else:
        note = f"{function}: none of its {len(parts)} inner calls grants a token permission."
    if intents:
        merged = Decoded(
            source="transaction",
            status="recognised",
            function=function,
            intents=tuple(intents[:MAX_INTENTS]),
            note=note,
            truncated=truncated,
            partial=bool(unknown),
        )
    else:
        merged = Decoded(
            source="transaction",
            status="unrecognised" if unknown else "no_approval",
            function=function,
            note=note,
            truncated=truncated,
        )
    trades = [swap for part in parts for swap in part.swaps]
    exits = [step for part in parts for step in part.exits]
    return _with_outflows(_with_trades(merged, trades, exits), flows)


def _self_permit(owner: str, router: str, data: str) -> Decoded:
    sig = SELF_PERMITS[data[:10]]
    token, amount_or_nonce, deadline, *_ = abi_decode(PERMIT_ARGS, bytes.fromhex(data[10:]))
    dai_style = "Allowed" in sig
    amount = 2**256 - 1 if dai_style else int(amount_or_nonce)
    intent = Intent(
        kind="erc20_permit",
        mode="set",
        target=token.lower(),
        token=token.lower(),
        owner=owner,
        spender=router,
        amount_raw=str(amount),
        unlimited=unlimited(amount),
        grants=amount > 0,
        expiration=int(deadline) or None,
    )
    return Decoded(source="transaction", status="recognised", function=sig, intents=(intent,))


def _permit2_intents(owner: str, details: list[Any], spender: str) -> list[Intent]:
    return [
        Intent(
            kind="permit2_permit",
            mode="set",
            target=PERMIT2,
            token=token.lower(),
            owner=owner,
            spender=spender.lower(),
            amount_raw=str(int(amount)),
            unlimited=unlimited(int(amount)),
            grants=int(amount) > 0,
            expiration=int(expiration),
        )
        for token, amount, expiration, _nonce in details
    ]


def _router_commands(
    owner: str, router: str, commands: bytes, inputs: list[bytes], v2: bool, depth: int
) -> list[Decoded]:
    if len(commands) != len(inputs) or len(commands) > MAX_INNER_CALLS:
        return [_unknown("Universal Router commands and inputs do not line up.")]
    parts: list[Decoded] = []
    for raw, payload in zip(commands, inputs, strict=True):
        command = raw & ROUTER_COMMAND_MASK
        if command in (ROUTER_PERMIT, ROUTER_PERMIT_BATCH):
            permit_type = PERMIT_SINGLE if command == ROUTER_PERMIT else PERMIT_BATCH
            (details, spender, _deadline), _sig = abi_decode([permit_type, "bytes"], payload)
            items = [details] if command == ROUTER_PERMIT else list(details)
            parts.append(_permit2_part(_permit2_intents(owner, items, spender)))
        elif command in ROUTER_NO_GRANT or (v2 and command in ROUTER_V2_NO_GRANT):
            name = ROUTER_NO_GRANT.get(command) or ROUTER_V2_NO_GRANT[command]
            flows, skipped = outflows.router_command(command, name, payload, owner, router)
            part = (
                _unknown(f"{name}: {', '.join(skipped)} not inspected")
                if skipped
                else _no_grant(name, f"{name}.")
            )
            part = _with_trades(part, *swaps.router_command(command, name, payload))
            parts.append(_with_outflows(part, flows))
        elif command == ROUTER_SUB_PLAN and depth < MAX_DEPTH:
            sub_commands, sub_inputs = abi_decode(["bytes", "bytes[]"], payload)
            outflows.check_overlap(sub_inputs, payload)
            parts += _router_commands(owner, router, sub_commands, list(sub_inputs), v2, depth + 1)
        else:
            parts.append(_unknown(f"Universal Router command 0x{command:02x} is not inspected"))
    return parts


def _permit2_part(intents: list[Intent]) -> Decoded:
    return Decoded(
        source="transaction",
        status="recognised",
        function="PERMIT2_PERMIT",
        intents=tuple(intents[:MAX_INTENTS]),
        truncated=len(intents) > MAX_INTENTS,
    )


def _universal_router(owner: str, to: str, data: str, depth: int) -> Decoded:
    sig, types = ROUTER_EXECUTES[data[:10]]
    raw = bytes.fromhex(data[10:])
    commands, inputs = abi_decode(types, raw)[:2]
    outflows.check_overlap(inputs, raw)
    parts = _router_commands(
        owner, to, commands, list(inputs), _router_v2(UNIVERSAL_ROUTERS[to]), depth
    )
    return _merge(f"Universal Router {sig}", parts)


def _forwarded_permit(data: str) -> Decoded:
    signer, (details, spender, _deadline), _sig = abi_decode(
        ["address", FORWARDED_PERMITS[data[:10]], "bytes"], bytes.fromhex(data[10:])
    )
    items = [details] if FORWARDED_PERMITS[data[:10]] == PERMIT_SINGLE else list(details)
    return _permit2_part(_permit2_intents(signer.lower(), items, spender))


def _account_batch(owner: str, data: str, depth: int) -> Decoded:
    mode, execution = abi_decode(["bytes32", "bytes"], bytes.fromhex(data[10:]))
    call_type = mode[0]
    # ERC-7821: other mode selectors encode the calls differently (78210002 is a batch of
    # batches), and a payload can be built to read as harmless calls under this layout.
    if mode[6:10] not in (bytes(4), bytes.fromhex("78210001")):
        return _unknown(f"Account execute mode 0x{mode[:10].hex()} is not inspected.")
    calls: list[tuple[str, int, bytes]]
    if call_type == 0x01:
        try:
            calls = list(abi_decode(["(address,uint256,bytes)[]"], execution)[0])
        except (DecodingError, ValueError, OverflowError):
            calls = list(abi_decode(["(address,uint256,bytes)[]", "bytes"], execution)[0])
    elif call_type == 0x00 and len(execution) >= 52:
        calls = [("0x" + execution[:20].hex(), int.from_bytes(execution[20:52]), execution[52:])]
    else:
        return _unknown(f"Account execute call type 0x{call_type:02x} is not inspected.")
    if len(calls) > MAX_INNER_CALLS:
        return _unknown(f"The batch has more than {MAX_INNER_CALLS} calls.")
    outflows.check_overlap([inner for _, _, inner in calls], execution)
    parts = [
        _decode_call(owner, target.lower(), "0x" + inner.hex(), depth + 1, int(value))
        for target, value, inner in calls
    ]
    return _merge("execute(bytes32,bytes) batch from your own account", parts)


def _decode_batch(owner: str, to: str, data: str, depth: int) -> Decoded | None:
    """Decode a call that carries other calls, or None if this is not one."""
    head = data[:10]
    if head not in MULTICALLS and head not in ROUTER_EXECUTES and head != ACCOUNT_EXECUTE:
        if head in OPAQUE_BATCHES:
            return _unknown(
                f"{OPAQUE_BATCHES[head]} makes another account act; its inner calls are not "
                "inspected, so it cannot be cleared.",
                OPAQUE_BATCHES[head],
            )
        return None
    if depth >= MAX_DEPTH:
        return _unknown("Batches nested this deep are not inspected.")
    try:
        if head in MULTICALLS:
            sig, types = MULTICALLS[head]
            raw = bytes.fromhex(data[10:])
            calls = abi_decode(types, raw)[-1]
            outflows.check_overlap(calls, raw)
            if len(calls) > MAX_INNER_CALLS:
                return _unknown(f"The multicall has more than {MAX_INNER_CALLS} calls.", sig)
            return _merge(sig, [_decode_call(owner, to, "0x" + c.hex(), depth + 1) for c in calls])
        if head in ROUTER_EXECUTES:
            if to not in UNIVERSAL_ROUTERS:
                return _unknown(
                    f"{ROUTER_EXECUTES[head][0]} sent to {to}, which is not a published "
                    "Uniswap Universal Router; its commands are not inspected.",
                    ROUTER_EXECUTES[head][0],
                )
            return _universal_router(owner, to, data, depth)
        if to != owner:
            return _unknown(
                "execute(bytes32,bytes) sent to another account runs its calls as that "
                "account; they are not inspected.",
                "execute(bytes32,bytes)",
            )
        return _account_batch(owner, data, depth)
    except (DecodingError, ValueError, OverflowError, TypeError) as exc:
        return _unknown(f"The batch calldata is malformed ({type(exc).__name__}).")


# Seaport 1.5 / 1.6 order structs (seaport-core ConsiderationBase.sol).
SEAPORT_ITEM = "uint8 itemType,address token,uint256 identifierOrCriteria,uint256 startAmount,"
SEAPORT_TYPES = {
    "OrderComponents": "address offerer,address zone,OfferItem[] offer,"
    "ConsiderationItem[] consideration,uint8 orderType,uint256 startTime,uint256 endTime,"
    "bytes32 zoneHash,uint256 salt,bytes32 conduitKey,uint256 counter",
    "OfferItem": SEAPORT_ITEM + "uint256 endAmount",
    "ConsiderationItem": SEAPORT_ITEM + "uint256 endAmount,address recipient",
}
SEAPORTS = frozenset(
    entry["address"]
    for entries in REGISTRY.values()
    for entry in entries
    if entry["name"].startswith("OpenSea Seaport")
)


def _types_problem(
    types: Any, primary: str, expected_types: dict[str, str] = PERMIT_TYPES, strict: bool = False
) -> str | None:
    """Why `message` may differ from what would be signed, or None if `types` is the
    recognised struct and nothing else. With strict, every struct must be a known one."""
    if not isinstance(types, dict) or primary not in types:
        return f"The types field does not define {primary}"
    pending, seen = [primary], set()
    while pending:
        name = pending.pop()
        if name in seen or name not in types:
            continue
        seen.add(name)
        fields = ",".join(f"{f['type']} {f['name']}" for f in types[name])
        expected = expected_types.get(name)
        witness = "Witness" in name and fields.startswith(f"{expected},")
        if (expected is not None or strict) and fields != expected and not witness:
            return f"{name} does not have the standard fields, so its message cannot be trusted"
        pending += [str(f["type"]).split("[")[0] for f in types[name]]
    # Some signers ignore primaryType and sign whichever struct no other struct refers to.
    if set(types) - seen - {"EIP712Domain"}:
        return f"The types field defines structs that {primary} does not use"
    return None


def _unsigned_domain(domain: dict[str, Any], types: Any) -> str | None:
    """A domain field that decides where the signature is valid, shown in the domain but left
    out of its declared type. Signers derive the type themselves when it is not declared."""
    if not isinstance(types, dict) or "EIP712Domain" not in types:
        return None
    declared = {(f["type"], f["name"]) for f in types["EIP712Domain"]}
    for field in (("uint256", "chainId"), ("address", "verifyingContract")):
        if field[1] in domain and field not in declared:
            return field[1]
    return None


MAX_LISTING_ITEMS = 32


def _seaport_listing(message: dict[str, Any], signer: str, seaport: str) -> Listing:
    """The order's offer and consideration. Amounts are read at their worst point for the
    signer: the most they could give, the least they could be paid."""
    if _address(message["offerer"]) != signer:
        raise ValueError("the order's offerer is not the signer")
    offer, consideration = message["offer"], message["consideration"]
    if not isinstance(offer, list) or not isinstance(consideration, list):
        raise ValueError("offer and consideration must be lists")
    if len(offer) + len(consideration) > MAX_LISTING_ITEMS:
        raise ValueError("the order has too many items to check")

    def item(raw: dict[str, Any], worst: Any) -> ListingItem:
        item_type = _int(raw["itemType"])
        if item_type > 5:
            raise ValueError("unknown Seaport item type")
        return ListingItem(
            item_type=item_type,
            token=_address(raw["token"]),
            identifier=str(_int(raw["identifierOrCriteria"])),
            amount_raw=str(worst(_int(raw["startAmount"]), _int(raw["endAmount"]))),
        )

    proceeds: list[ListingItem] = []
    others: list[tuple[str, ListingItem]] = []
    for raw in consideration:
        paid = item(raw, min)
        recipient = _address(raw["recipient"])
        if recipient == signer:
            proceeds.append(paid)
        else:
            others.append((recipient, paid))
    return Listing(
        marketplace=seaport,
        offer=tuple(item(raw, max) for raw in offer),
        proceeds=tuple(proceeds),
        to_others=tuple(others),
        end_time=_int(message["endTime"]),
    )


# Typed-transaction prefixes (EIP-2718) and RLP list prefixes of a legacy transaction.
RAW_TX_PREFIXES = (b"\x01", b"\x02", b"\x03", b"\x04")
# A whole Sign-In with Ethereum message (ERC-4361), first character to last.
SIWE_MARKER = "wants you to sign in with your Ethereum account"
SIWE = re.compile(
    rf"(?:[a-z][a-z0-9+.-]*://)?(?P<domain>[A-Za-z0-9.-]+(?::\d+)?) {SIWE_MARKER}:\n"
    r"0x[0-9a-fA-F]{40}\n(?:\n[^\n]+\n)?\n{1,2}"
    r"URI: (?P<uri>\S+)\nVersion: 1\nChain ID: \d+\nNonce: [A-Za-z0-9]{8,}\nIssued At: \S+"
    r"(?:\nExpiration Time: \S+)?(?:\nNot Before: \S+)?(?:\nRequest ID: [^\n]*)?"
    r"(?:\nResources:(?:\n- (?!urn:recap:)\S+)*)?\n?"
)
# Layer 2 accounts and trading keys made from a signature (zkSync Lite, StarkEx, Immutable X,
# Loopring): whoever gets the signature gets the account. The wording is each app's own, so this
# list is not complete, and any other free text warns.
KEY_MESSAGE = "key-making message"
KEY_TEXT = re.compile(
    r"\bonly sign this (?:message|request|key)\b|\baccess (?:zksync|loopring)\b|\bstark ?key\b"
    r"|\bkey nonce\b|\b(?:derive|generate|create|recover|unlock|reveal)\b.{0,40}"
    r"\b(?:keys?|keypair|seed)\b",
    re.I,
)


def _sign_in_problem(text: str) -> str | None:
    """Why a login message is not a standard one, or None when it is."""
    match = SIWE.fullmatch(text)
    if match is None:
        return "It looks like Sign-In with Ethereum but does not follow the standard"
    try:
        host = urlsplit(match["uri"]).netloc
    except ValueError:
        host = ""
    if host.lower() != match["domain"].lower():
        return "This login names one site and gives the address of another"
    return None


def decode_message(message: str) -> Decoded:
    """A personal_sign / eth_sign message. A bare 32-byte hash or raw transaction bytes can
    authorise anything, and the signer cannot see what. Text grants nothing on-chain, but its
    signature can be a login, an order or a key, so only a standard login is recognised."""

    def result(**fields: Any) -> Decoded:
        return Decoded(source="message", **fields)

    # Signers accept 0X, odd digit counts and stray spaces, and sign the bytes. Read it so too.
    # MetaMask also reads hex without its prefix, so text as long as a hash counts as one.
    if match := re.fullmatch(r"\s*(?:0[xX]([0-9a-fA-F]+)|([0-9a-fA-F]{64,}))\s*", message):
        digits = match[1] or match[2]
        message = "0x" + digits.zfill(len(digits) + len(digits) % 2)
    raw: bytes | None = None
    if HEX.fullmatch(message) and len(message) > 2:
        raw = bytes.fromhex(message[2:])
    if raw is not None and len(raw) == 32:
        return result(
            status="unrecognised",
            blind=True,
            function="32-byte hash",
            note="The message is a bare 32-byte hash. Its signature can authorise a "
            "transaction, a permit or an order, and nothing shows which.",
        )
    if raw is not None and (raw[:1] in RAW_TX_PREFIXES or raw[:1] >= b"\xc0") and len(raw) > 32:
        return result(
            status="unrecognised",
            blind=True,
            function="raw transaction bytes",
            note="The message looks like raw transaction bytes; signing it may sign a "
            "transaction you cannot see.",
        )
    text = message
    if raw is not None:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return result(
                status="unrecognised",
                function="binary message",
                note="The message is binary data that is not text, so what it authorises "
                "cannot be shown.",
            )
    if any(ord(c) < 32 and c not in "\n\r\t" for c in text):
        return result(
            status="unrecognised",
            function="binary message",
            note="The message contains control characters, so it cannot be shown as text.",
        )
    if KEY_TEXT.search(" ".join(text.split())):
        return result(
            status="unrecognised",
            blind=True,
            function=KEY_MESSAGE,
            note="Apps use text like this to make an account's key out of your signature. Whoever "
            "receives the signature can control that account.",
        )
    if SIWE_MARKER in text:
        if problem := _sign_in_problem(text):
            return result(
                status="unrecognised",
                function="unusual login message",
                note=f"{problem}, so what the signature is for is unknown.",
            )
        return result(
            status="no_approval",
            function="Sign-In with Ethereum",
            note="This is a Sign-In with Ethereum login. It grants no token permission; check "
            "that the site asking is the one you meant to log in to.",
        )
    return result(
        status="unrecognised",
        function="text message",
        note="Free text grants no token permission on-chain, but a site can use its signature to "
        "log in as you, place an order or make a key, and the text does not have to say so.",
    )


def decode_typed_data(typed: dict[str, Any], owner: str | None) -> Decoded:
    """EIP-712 payloads that grant spending power: EIP-2612 Permit and Permit2 formats."""

    def unknown(note: str) -> Decoded:
        return Decoded(source="signature", status="unrecognised", note=note)

    try:
        domain = typed.get("domain") or {}
        primary = str(typed.get("primaryType") or "")
        message = typed.get("message") or {}
        if not isinstance(domain, dict) or not isinstance(message, dict):
            return unknown("Typed data must have object domain and message fields.")
        chain_id = _int(domain["chainId"]) if "chainId" in domain else None
        verifying = _address(domain.get("verifyingContract"))
        if unsigned := _unsigned_domain(domain, typed.get("types")):
            return unknown(
                f"The types field leaves {unsigned} out of the domain, so it is shown but not "
                "signed."
            )
        dai = primary == "Permit" and not _types_problem(typed.get("types"), primary, DAI_PERMIT)
        if primary in PERMIT_TYPES and not dai:
            problem = _types_problem(typed.get("types"), primary)
            if problem:
                return unknown(f"{problem}.")
        if primary == "OrderComponents":
            if verifying not in SEAPORTS:
                return unknown(
                    f"OrderComponents names verifying contract {verifying}, which is not a "
                    "published Seaport."
                )
            problem = _types_problem(typed.get("types"), primary, SEAPORT_TYPES, strict=True)
            if problem:
                return unknown(f"{problem}.")
            listing = _seaport_listing(message, _address(owner), verifying)
            return Decoded(
                source="signature",
                status="recognised",
                function="Seaport OrderComponents",
                listing=listing,
                domain_chain_id=chain_id,
                outflows=tuple(
                    Outflow(
                        kind="listing",
                        recipient=None,
                        asset=item.token if item.item_type else None,
                        amount_raw=item.amount_raw,
                        token_id=item.identifier if item.item_type >= 2 else None,
                        via="Seaport order",
                    )
                    for item in listing.offer[:MAX_OUTFLOWS]
                ),
                truncated=len(listing.offer) > MAX_OUTFLOWS,
            )
        intents: list[Intent] = []
        if dai:
            allowed = message["allowed"]
            if not isinstance(allowed, bool):
                raise ValueError("allowed must be true or false")
            intents.append(
                Intent(
                    kind="erc20_permit",
                    mode="set",
                    target=verifying,
                    token=verifying,
                    owner=_address(message["holder"]),
                    spender=_address(message["spender"]),
                    amount_raw=str(2**256 - 1 if allowed else 0),
                    unlimited=allowed,
                    grants=allowed,
                    expiration=_int(message["expiry"]) or None,
                )
            )
        elif primary == "Permit":
            amount = _int(message["value"])
            intents.append(
                Intent(
                    kind="erc20_permit",
                    mode="set",
                    target=verifying,
                    token=verifying,
                    owner=_address(message["owner"]),
                    spender=_address(message["spender"]),
                    amount_raw=str(amount),
                    unlimited=unlimited(amount),
                    grants=amount > 0,
                    expiration=_int(message["deadline"]),
                )
            )
        elif primary in ("PermitSingle", "PermitBatch") or "TransferFrom" in primary:
            if verifying != PERMIT2:
                return unknown(
                    f"{primary} names verifying contract {verifying}, which is not Permit2."
                )
            signer = _address(owner)
            spender = _address(message["spender"])
            if primary in ("PermitSingle", "PermitBatch"):
                details = message["details"]
                for item in details if isinstance(details, list) else [details]:
                    amount = _int(item["amount"])
                    intents.append(
                        Intent(
                            kind="permit2_permit",
                            mode="set",
                            target=PERMIT2,
                            token=_address(item["token"]),
                            owner=signer,
                            spender=spender,
                            amount_raw=str(amount),
                            unlimited=unlimited(amount),
                            grants=amount > 0,
                            expiration=_int(item["expiration"]),
                        )
                    )
            elif primary in PERMIT_TYPES:
                permitted = message["permitted"]
                for item in permitted if isinstance(permitted, list) else [permitted]:
                    amount = _int(item["amount"])
                    intents.append(
                        Intent(
                            kind="permit2_transfer",
                            mode="one_time",
                            target=PERMIT2,
                            token=_address(item["token"]),
                            owner=signer,
                            spender=spender,
                            amount_raw=str(amount),
                            unlimited=unlimited(amount),
                            grants=amount > 0,
                            expiration=_int(message["deadline"]),
                        )
                    )
            else:
                return unknown("This Permit2 message type is not recognised.")
        else:
            return unknown(
                f"Typed data of type {safe_label(primary) or 'unknown'} is not a recognised permit."
                " It may still authorise transfers (for example a marketplace order)."
            )
    except (KeyError, TypeError, ValueError) as exc:
        return unknown(f"Typed data is malformed: {exc}.")
    return Decoded(
        source="signature",
        status="recognised",
        function=primary,
        intents=tuple(intents[:MAX_INTENTS]),
        partial="Witness" in primary,
        note="The permit carries a witness, an order for the spender to follow. TraceIntel does "
        "not read it, so check who it pays."
        if "Witness" in primary
        else "",
        domain_chain_id=chain_id,
        truncated=len(intents) > MAX_INTENTS,
    )
