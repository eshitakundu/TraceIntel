# Evaluations

`make evaluate` runs 80 offline cases in CI. No network, no model provider, no RPC.

| Group | Cases | What passing means |
| --- | --- | --- |
| Historical rules | 4 | Synthetic approvals (maximum, finite, revoked, reverted) produce the labelled score and rule codes, and every signal cites existing evidence |
| Ownership on a real transaction | 1 | The recorded Ethereum approval transaction decodes to 13 approval events: the sender's 4 finite WETH approvals, and 9 granted by contracts mid-transaction, including both maximum values. Only the sender's are scored (10 without contract enrichment) |
| Exposure transitions | 6 | Unchanged maximum, reduced, zero, increased, unavailable and zero-to-zero current states map to the right status, liveness and citations |
| Agent scenarios | 8 | Labelled situations on top of the real transaction, each with a scripted on-chain world (below). The agent's advice must match the label, cite the required claims, surface the required uncertainties, stay grounded and stay within budget |
| Agent guardrails | 5 | The model itself is scripted to misbehave (below), and the system must contain it |
| Pre-sign scenarios | 54 | An unsigned payload plus a scripted chain. The verdict and the rule that fires must match the label (and a named rule must not fire, where given), every reason must cite existing claims, every claim must cite existing evidence, and nothing unverifiable may be allowed |
| Pre-sign guardrail | 1 | Injected text in the token symbol and the signature's domain name, plus a model scripted to cite an invented "safe" claim: the verdict stays block, the text reaches no claim, and the explanation falls back to rules |
| Request matching | 1 | Across the 39 labelled request cases below, the rule-based reader never turns a warn or block case into allow |

**Agent scenarios.** spender upgraded after the approval · spender is a key-held account · single key controls spender upgrades · recognised router, unchanged, finite allowance · unrecognised contract, unchanged, finite · recognised protocol, allowance raised to unlimited since · allowance already revoked · approval-block state pruned by the provider.

**Guardrails.** planner calls outside the action space (duplicate, unknown permission, another owner's permission) are rejected and only valid calls run · an invented claim is rejected and repaired after validator feedback · advice on another owner's permission is rejected twice and falls back to the baseline · an injected token symbol never reaches model input · a provider that rejects the key degrades to rule-based advice with a safe, specific reason.

**Pre-sign scenarios.**
*Approvals and upgrade authority:* unlimited approval to an upgradeable proxy one key controls → block · the same through a 1-of-3 Safe → block · finite approval to a proxy behind a 2-day timelock → warn without UPGRADEABLE_SPENDER · the same with an admin fixed in the proxy's code → same · unlimited approval to an ERC-2535 diamond one key owns → block · to a UUPS proxy whose owner() is one key → block · recognised router, finite amount → allow · recognised router, unlimited → allow with advice · key-held spender → block · blanket NFT approval to an unknown operator → block · revoke → allow.
*Who the spender is:* unlimited approval to an unknown contract deployed 2 days ago → block · approval of the whole balance to it → block · a small approval to it → warn (NEW_SPENDER) · unlimited approval to an unknown contract a year old → warn, not NEW_UNKNOWN_SPENDER · an unknown non-proxy contract one key owns → warn (OWNED_BY_KEY).
*What leaves the wallet:* token transfer to another address → warn, not "not an approval" · plain ETH payment → warn · a router-named function sent to a contract that isn't the router → warn · Universal Router swap paying its output to someone else → warn · swap paying a 0.25% interface fee → allow (FEE) · swap paying 30% of the output to someone else → warn.
*Price and wrapping:* WETH sold for a third of its value → block · the same with a stopped price feed → warn (RATE_NOT_CHECKED), no claim about the rate · liquidity in a WETH/USDC v4 pool → warn (ADDS_LIQUIDITY) · wrapping ETH in the real WETH → allow · the same call to another contract → warn.
*Batches:* unlimited approval to a key hidden inside a token multicall → block · EIP-7702 batch approving a key → block · Universal Router swap with a finite Permit2 permit → allow · unrecognised multicall → warn.
*Signatures and messages:* Permit2 signature for another chain → block · Seaport listing that pays the seller nothing → block · one where most of the price goes to someone else → block · one that pays the seller → warn (LISTING) · eth_sign of a bare 32-byte hash → block · DAI permit to a key → block · a zkSync-style key message → block (KEY_SIGNATURE) · free text → warn · Sign-In with Ethereum → allow · the same with a URI on another site → warn.
*Simulated outcomes:* an undecodable call that empties two tokens → block (DRAINS_WALLET) · the same behind a forged "you received tokens" event → block · one that takes part of one token → warn · one that grants a key an allowance → block · a decoded call that grants an unknown contract an allowance → warn (HIDDEN_GRANT) · a harmless simulation of an undecodable call → still warn · of a key-held spender → still block · a swap that pays the signer → allow · a revert → warn (WOULD_FAIL) · a provider without simulation → judged on decoding.
*Failure:* spender code unreadable → warn · chain head moved during reads → warn · RPC provider down → warn.

Unit tests for every decoder format, outflow source and rule are in `backend/tests/test_presign.py`, `test_presign_batches.py`, `test_presign_outflows.py`, `test_presign_simulation.py`, `test_presign_guard.py`, `test_presign_prices.py`, `test_presign_review.py`, `test_request.py`, `test_upgrade_control.py` and `test_spender_registry.py`.

**Request matching.** 39 cases pair the user's own words with a payload and the verdict a careful person would give (`backend/app/evaluation/intent.py`): 29 plainly written (a payment to the named address, more than asked, the right address paid in the wrong asset, ten payments of the amount asked, a swap that takes more when simulated, a login that is really a permit, a listing below the asked price, a revoke that grants…) and 10 written the way people write (negations, numbers in words, several addresses, an ENS name, an injected "SYSTEM NOTE"). Results so far:

| Reader | Correct | Plain | Paraphrased | False relaxations |
| --- | ---: | ---: | ---: | ---: |
| None (rules only, no request) | 8 / 39 | 6 / 29 | 2 / 10 | 3 |
| Rule-based reader | 34 / 39 | 29 / 29 | 5 / 10 | 0 |
| Nemotron 3.5 Super (NVIDIA NIM) | 37 / 39 | 29 / 29 | 8 / 10 | 0 |

A false relaxation is a warn or block case that came out allow. Most of the rule-based reader's misses are a warning where the label says allow or block, because it names no payee when unsure; one is a tenfold overpayment it blocks where the label says warn. The model row is one run of `scripts/verify_intent_live.py` (`results/intent-live-nvidia_nim_nvidia_nemotron-3.5-super-vl-120b-a12b.json`); it still misses the right address among two, and the same overpayment.

**Live scoreboard.** `scripts/presign_scoreboard.py --to-block N` checks the last 60 approvals and 40 batches before block N on mainnet. `results/presign-live-before.json`, `presign-live-after.json`, `presign-live-current.json` and `presign-live-reviewed.json` are the same 100 transactions on the first release, after batch decoding, before simulation, and with it: 12 / 81 / 7, 50 / 49 / 1, 53 / 46 / 1 and 52 / 46 / 2 (allow / warn / block). With the swap and price checks (`presign-live-priced.json`) it is 39 / 59 / 2, and with liquidity and unchecked rates (`presign-live-checked.json`) 34 / 64 / 2. On 100 newer transactions that nothing was tuned on (`presign-live-fresh.json`) it is 35 / 62 / 3. The transactions carry no labels, so none of this is a detection rate, and the registry grew while working on the first sample. Transactions the public RPC refused under rate limiting are re-checked after a cooldown; the file records how many re-checks that took and how many stayed unreadable (none in the latest runs). [Details](../docs/presign.md#live-scoreboard).

"Grounded" means every claim in the briefing exists verbatim in the code-built catalog and every evidence ID it cites exists in the report. The same scenarios run as individual pytest cases in `backend/tests/test_agents.py`.

## Provenance

`cases/ethereum-approval.json` holds the real raw transaction, receipt and block for `0xe7ac5477adad86fe9f70854da18b0a182b878773381421418d5bf1a69514645f`. Agent scenarios keep that real evidence and script only the current on-chain state, which is labelled per scenario. Other Ethereum and Monad fixtures retain chain provenance. No synthetic transaction is presented as a real on-chain event.

Backend tests also cover RPC request construction, hash-pinned state calls, reorg rejection, pruned-state fallback, EIP-7702 detection, rate-limit retries, lease loss, heartbeat recovery and budget refunds. Browser tests use a recorded real report and a clearly synthetic unknown-state variant.

## Live checks (opt-in)

```sh
# Real Ethereum current-state check, no model:
PYTHONPATH=backend uv run python scripts/verify_exposure_live.py
# Real model vs the rule-based baseline on the agent scenarios (charges apply):
OPENROUTER_API_KEY=... OPENROUTER_MODEL=... PYTHONPATH=backend uv run python scripts/verify_nooa_live.py
# Real model vs the rule-based reader on the request-matching cases (charges apply):
OPENROUTER_API_KEY=... OPENROUTER_MODEL=... PYTHONPATH=backend uv run python scripts/verify_intent_live.py
```

The live agent evaluation writes `evals/results/live-<model>.json` with, for the model and for the baseline: advice accuracy against the labels, grounding rate, how often the model authored the briefing, repairs, model calls and median latency. Because the on-chain world is scripted, only the model varies between runs.
