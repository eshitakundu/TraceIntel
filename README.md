<p align="center">
  <a href="https://traceintel.eshita.dev/check"><img src="docs/images/header.svg" width="100%" alt="What is your agent about to sign? You asked your agent to send 50 USDC to 0x1111…1111. The cheque it wrote pays 0x0000…beef, so it is stamped BLOCK."></a>
</p>

<p align="center">
  <a href="https://traceintel.eshita.dev">Live app</a> ·
  <a href="https://traceintel.eshita.dev/check">Pre-sign check</a> ·
  <a href="https://drive.google.com/file/d/1-5eEX6gudDaP5FLFxx9WotcHQ9CJlThD/view">1:56 walkthrough</a> ·
  <a href="docs/presign.md">Pre-sign design</a> ·
  <a href="docs/agents.md">Agent design</a> ·
  <a href="evals/README.md">Evaluations</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/api.md">API</a>
</p>

# TraceIntel

**A pre-sign guardrail for AI agents with wallets.** Before an agent signs a transaction, a permit or a message, it asks TraceIntel over MCP: *does this hand out spending power or send assets, to whom, and is that what the user asked for?* The answer is **allow**, **warn** or **block**, with every reason tied to on-chain evidence. A [signing guard](#enforce-it-the-signing-guard) can enforce that answer in front of the wallet. You can also [try it in the browser](https://traceintel.eshita.dev/check) with ready-made examples. The same web app works in reverse: paste an old transaction and see what its approvals still allow today.

<table>
  <tr>
    <td width="33%" align="center" valign="top"><img src="docs/images/allow.svg" width="100%" alt="Allow"><br>A published protocol contract, or exactly what the user asked for.</td>
    <td width="33%" align="center" valign="top"><img src="docs/images/warn.svg" width="100%" alt="Warn"><br>An unknown spender, a rate that can't be checked, or a read that failed. Ask the owner first.</td>
    <td width="33%" align="center" valign="top"><img src="docs/images/block.svg" width="100%" alt="Block"><br>A payment to someone else, an emptied wallet, or a blind signature. Don't sign.</td>
  </tr>
</table>

![The pre-sign check blocking a USDC transfer that pays a different address than the one the user asked for](docs/screenshots/presign-check.png)

## The problem

Wallet drains rarely need a hack. The victim signs something: an unlimited approval to a contract deployed that morning, a "login" that is really a Permit2 signature, an NFT listing for zero. An AI agent with a wallet is easier to talk into this than a person, through prompt injection in a web page or token name, or because a payload doesn't match what the user asked. Block explorers show what a transaction did, after the fact. An agent needs to know *before* signing.

## How it decides

<img src="docs/images/flow.svg" width="100%" alt="The user's request, the payload and the chain all go into fixed rules, which answer allow, warn or block.">

1. **Decode** what the payload grants (ERC-20, Permit2 and NFT approvals; EIP-2612 and Permit2 signatures, also inside multicalls, Universal Router plans and EIP-7702 batches) and what it *sends* (transfers, ETH, swap outputs, router payments, Uniswap v4 takes, Seaport listings).
2. **Simulate** the transaction at the checked block and measure the signer's balances and allowances before and after it, so an undecodable call still shows what it takes. Token amounts come from balances, not from event logs, which any contract can forge (which NFTs left does come from logs). A clean simulation never clears a warning, because a contract can detect one.
3. **Read** the owner's balance and allowances, and investigate each spender at one block pinned by hash and revalidated: is it a key or a contract, an EIP-1967 proxy, a beacon or a diamond; who controls upgrades (through Safes, timelocks and `owner()` chains); who owns it; when it was deployed; is it one of 57 published protocol contracts.
4. **Compare** with the user's request, when the agent passes it.
5. **Decide** with fixed rules. Examples: a fresh unknown contract granted the whole balance → block; a listing that pays you nothing → block; a "sign in" that is actually a permit → block; a payment to an address other than the one the user typed, or of more than they asked → block; a call that empties two of your tokens and returns nothing → block; an unlimited approval to Uniswap's router → allow with advice; a swap that returns under half of what it takes, by Chainlink prices → block; a swap into an unlisted token, with no minimum output, or at a rate that can't be checked → warn; adding liquidity → warn; free text to sign → warn; anything undecoded or unreadable → warn, never allow.

<details>
<summary>The full pipeline, step by step</summary>

```mermaid
flowchart LR
  U[User's request<br/>in their words] --> R{{Reader<br/>model or rules}}
  R -->|grounded fields only| X[Compare]
  P[Payload: tx, typed data<br/>or message] --> D[Decode<br/>permissions + outflows]
  D --> C[Read chain at one<br/>pinned block]
  P --> S[Simulate<br/>balances + allowances<br/>before and after]
  S --> C
  S --> V
  S --> X
  C --> T[Spender tools: code, upgrade<br/>authority, owner, age, registry]
  T --> V[Fixed rules]
  D --> X --> V
  V --> O[allow / warn / block<br/>+ reasons + evidence]
```

</details>

## Where the model fits, and why it can't make things up

Rules can tell what a payload does. They can't tell whether that's what the user wanted: "send 0.2 ETH to my brother at 0xc01d…, not the old address 0xbaba… which got hacked" is a sentence, not calldata. That reading is the model's job.

- **The model reads only the user's words.** It never sees the payload, so injected text in a token name or a typed-data field can't steer it.
- **Grounded or rejected.** Every address, number and asset in its reading must appear in the request. An invented recipient gets one repair with the exact problem, then the rule-based reader takes over.
- **It can tighten, not loosen.** No reading can relax a verdict, by a model or by rules. Only a strict parser can: every word of the request must be understood as a plain instruction ("send 0.5 ETH to 0x…"), and the payload must be exactly that payment, in the real token and not one that borrowed its name. Over MCP even that clears nothing by default, because the agent being checked is the one passing on the words.
- **Code writes every sentence.** Reasons and claims are built from evidence. The optional explanation model only selects claim IDs, through the same validator.

**Does the model earn its place?** For reading requests, on a small test, yes. 39 labelled request cases, 10 of them paraphrased the way people write (negations, numbers in words, several addresses, an injected instruction):

| Reader | Correct | Plain requests | Paraphrased | False relaxations |
| --- | ---: | ---: | ---: | ---: |
| No request (rules alone) | 8 / 39 | 6 / 29 | 2 / 10 | 3 |
| Rule-based reader | 34 / 39 | 29 / 29 | 5 / 10 | **0** |
| Nemotron 3.5 Super (NVIDIA NIM) | 37 / 39 | 29 / 29 | 8 / 10 | **0** |

The rule-based reader handles plainly written requests and refuses to guess on the rest; the model blocks three mismatches that the rules only warn about, for a median 1.3 seconds a request. That is one run, on ten paraphrased cases written for this project, so it is a sign and not a benchmark. CI enforces zero false relaxations for the rule-based reader. A model needs a provider key, so it isn't scored in CI ([the run](evals/results/intent-live-nvidia_nim_nvidia_nemotron-3.5-super-vl-120b-a12b.json)): `scripts/verify_intent_live.py` scores any OpenRouter or NVIDIA NIM model on the same 39 cases, with the same measures.

The web app's agent (which picks investigation tools and writes the briefing) taught the lesson behind this design: on 8 labelled scenarios the rule-based baseline scored 8/8 and the best model that wrote its own advice 7/8, while every run stayed grounded. A model with nothing to add only adds latency. [Details](docs/model-vs-baseline.md).

## Use it from an agent (MCP)

```sh
uv sync
uv run python scripts/presign_mcp.py    # stdio; RPC URLs come from .env
claude mcp add traceintel -- uv --directory /path/to/TraceIntel run python scripts/presign_mcp.py
```

| Tool | Input |
| --- | --- |
| `check_approval_before_signing` | `chain`, `tx` = `{from, to, data, value}`, optional `user_request`, `explain` |
| `check_signature_before_signing` | `chain`, `owner`, `typed_data` (EIP-712), optional `user_request`, `explain` |
| `check_message_before_signing` | `message` (personal_sign / eth_sign), optional `chain`, `user_request` |

All three are read-only: nothing is signed or sent. The web page at `/check` calls the same check through `POST /api/v1/presign`, on rules only. Without a model key everything runs on rules: on mainnet over a free public RPC, the median check took 1.7 s on the latest run and 0.7 to 3.2 s on earlier ones, mostly waiting for the provider. Full rule list, output format and limits: [docs/presign.md](docs/presign.md).

<details>
<summary>Example: an unlimited USDC approval to a private-key account</summary>

```json
{"chain": "ethereum",
 "tx": {"from": "0x28C6c06298d514Db089934071355E5743bf21d60",
        "to": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
        "data": "0x095ea7b3000000000000000000000000000000000000000000000000000000000000deadffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"}}
```

The answer, shortened:

```json
{
  "verdict": "block",
  "headline": "BLOCK: Spender 0x0000…dead is a private-key account, not a contract: whoever holds the key could move the tokens at any time.",
  "reasons": [
    {"rule": "SPENDER_IS_KEY", "severity": "block", "claim_ids": ["p0", "p0:spender"]},
    {"rule": "UNKNOWN_SPENDER", "severity": "warn", "claim_ids": ["p0", "p0:known"]},
    {"rule": "UNLIMITED_AMOUNT", "severity": "warn", "claim_ids": ["p0", "p0:reach", "p0:known"]}
  ],
  "claims": [
    {"id": "p0:reach", "text": "0x28c6…1d60 holds 52,363.119552 USDC at the checked block, so 0x0000…dead could move all of it, and any USDC received later.", "evidence_ids": ["presign:state:p0"]}
  ],
  "note": "Read-only check. Nothing was signed or sent."
}
```

Each `evidence_ids` entry points into the response's `evidence` list, which holds the raw RPC queries and results.
</details>

## Enforce it: the signing guard

MCP tools are advice, and an agent talked into signing can be talked out of asking. The guard is a JSON-RPC proxy in front of a local signer, so nothing is signed unchecked:

```sh
uv run python scripts/presign_guard.py --wallet-url http://127.0.0.1:8545
# point the agent at http://127.0.0.1:8546
```

Blocks and, by default, warnings are refused with their reasons. Unknown methods, unread transaction fields and failed checks are refused too. Only the operator can allow a payee (`--allow-recipient`) or accept warnings. [Details](docs/presign.md#signing-guard).

## The web app: what does an old approval still allow?

Paste an Ethereum or Monad transaction hash. TraceIntel decodes every approval it emitted (separating the sender's own from those contracts granted each other mid-transaction), reads today's allowance, balance and spender code at a pinned block, and runs an investigation agent over the live permissions: was the spender upgraded since, does one key control its upgrades, is it a known protocol? Every sentence of the advice links to its evidence, and "How the agent worked" shows every plan, tool call, rejection and repair. Read-only, no wallet connection. [Methodology](docs/methodology.md) · [Exposure](docs/exposure.md).

![A TraceIntel report: the agent's briefing and recommended action, then what the approval allowed when signed beside what it can still spend](docs/screenshots/exposure-dashboard.png)

## Evidence it works

- **80 offline evaluation cases in CI** (`make evaluate`): 54 labelled pre-sign scenarios on a scripted chain (fresh drainer contracts, diamonds, UUPS proxies, 1-of-N Safes, timelocks, swaps paying a third party, interface fees, Seaport listings for nothing, blind hashes, key-making messages, liquidity traps, RPC failures, a reorg mid-check, simulated drains and hidden approvals), 8 agent scenarios, 6 adversarial guardrail cases in which the model itself is scripted to misbehave, request-matching safety, and historical rules. [List](evals/README.md).
- **473 tests:** 426 backend (pytest, on SQLite and PostgreSQL in CI), 26 frontend unit tests, 21 Playwright browser tests, with the layout checked at four widths; mypy strict, ruff, ESLint, a Docker smoke test.
- **With a real signer:** `scripts/verify_guard_anvil.py` puts the guard in front of Anvil on a fork of mainnet and sends 16 requests to the real USDC, WETH and Uniswap contracts. All 16 ended as they should, checked on the chain afterwards.
- **On real traffic:** `scripts/presign_scoreboard.py` runs the check on 100 Ethereum approvals and batches. On a sample taken after the rules were fixed: 35 allow (23 of them revokes), 62 warn, 3 block (two unlimited approvals to private-key accounts, and one to a proxy one key can replace). On the sample used during development: 34 / 64 / 2, versus 12 / 81 / 7 on the first release. The transactions carry no labels, so this shows how often it answers what, not how many drainers it catches: that has not been measured. [Breakdown](docs/presign.md#live-scoreboard).

## Limitations

- **A simulation is one possible run.** A contract can detect it and behave, so it only adds warnings and blocks. It needs an RPC with `eth_simulateV1`; without one, the check says so and relies on decoding.
- **A verdict is for the checked block.** An upgrade can land between the check and inclusion; pending timelock operations aren't read.
- **Owner-only code isn't analysed.** "One key owns this contract" is reported, not what the owner can do with it.
- **The web app checks one transaction, not a wallet.** Wallet-wide scans need an indexer.
- **Few prices, so many warnings.** A rate can be checked only when Chainlink prices both tokens, on Ethereum. Any other swap warns, honest or not, and so does every swap on Monad.
- **Liquidity isn't analysed.** A pool's price and hook aren't read, so adding liquidity always warns.
- **Messages are judged by their wording.** Only a standard Sign-In with Ethereum message is allowed, and the check can't see which site is asking.
- **Recognition is a registry of 57 contracts**, each linked to the protocol's own docs. Identity is not safety, and the long tail of honest contracts is unknown.

## Run locally

Requires Python 3.12, uv, Node 22.12+ and Make. The web backend and the evaluations need Linux or macOS (NOOA imports `fcntl`), so use WSL or Docker on Windows. The MCP server and the signing guard also run on Windows itself, on rules only.

```sh
cp .env.example .env   # RPC URLs; optional OPENROUTER_API_KEY or NVIDIA_API_KEY
make install
make backend           # migrations, then localhost:8000
make frontend          # localhost:5173
make check             # lint, types, unit tests, build
make evaluate          # 80 offline evaluation cases
```

## Stack

| Layer | Technology |
| --- | --- |
| Agent | NOOA (NVIDIA) `PredictStrategy` over OpenRouter or NVIDIA NIM, typed tool calls, grounding validators, MCP (Python SDK, stdio) |
| Backend | Python 3.12, FastAPI, Pydantic, SQLAlchemy, Alembic, job leases, per-client and model budgets |
| On-chain | EVM JSON-RPC, ABI and event decoding, EIP-1898 pinned reads, EIP-1967, ERC-2535, EIP-7702, Permit2, Universal Router, Uniswap v4, Seaport, `eth_simulateV1` |
| Frontend | React 19, TypeScript, Vite |
| Infrastructure | Docker on Render, PostgreSQL, Cloudflare Workers, GitHub Actions |

The live demo runs on Render's free tier, so the first visit after a quiet period can take up to two minutes to wake; the UI retries on its own. [Deployment](docs/deployment.md).

## License

MIT. See [LICENSE](LICENSE).
