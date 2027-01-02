# Developer API

Local base: http://localhost:8000/api/v1. Production clients use the public Cloudflare origin. OpenAPI: /openapi.json; the site's /docs page covers the same calls (`frontend/src/pages/ApiDocs.tsx`). Running the API locally also gives FastAPI's interactive docs at http://localhost:8000/docs.

| Method | Path | Result |
|---|---|---|
| GET | /health | Process liveness; not provider readiness |
| GET | /ready | Database and job-lease readiness; no paid provider calls |
| GET | /chains | Supported chain metadata without RPC credentials |
| POST | /analyses | 202 persisted job, or cached existing job |
| GET | /analyses/{uuid} | Status, actual stage, report ID or safe error |
| GET | /reports/{uuid} | Immutable stored report |
| GET | /reports/{uuid}/download | JSON attachment |
| POST | /presign | Pre-sign verdict (allow/warn/block) for an unsigned payload; synchronous, rules only |

Supported chain slugs are `ethereum` (chain ID 1) and `monad` (chain ID 143). The same request contract applies to both.

Submit:
```json
{
  "chain": "ethereum",
  "transaction_hash": "0xe7ac5477adad86fe9f70854da18b0a182b878773381421418d5bf1a69514645f"
}
```

Poll the returned job ID until complete or failed. Complete jobs include report_id. Stages may finish between polls; the API never fabricates progress percentages.

Errors: 403 production POST sent to the origin without the proxy token; 422 invalid hash/network; 404 missing job/report; 413 oversized body; 429 request/queue/daily limit; 503 cache revalidation unavailable. Jobs record pending/not-found transactions, provider failures and timeouts as failed. RPC/provider error bodies and credential-bearing URLs are not exposed.

POST bodies require Content-Length and at most 4096 bytes (64 KB for /presign). Default limits: 20 submissions per client/hour, 100 new analyses/day, 20 interpreted analyses/day, two simultaneous pipelines and a queue bounded at 16 tasks. An analysis has at most four model steps (two planning rounds, a briefing and one repair). Each may retry once when the answer is malformed, and each call has a 30-second timeout and bounded output. A transaction that is not found refunds its daily reservation. Daily limits are UTC buckets.

Production writes require the private proxy token at the origin; the public Worker supplies it. The Worker forwards Cloudflare's client IP and replaces caller-supplied identity headers. Direct origin users cannot bypass the public request budget without the token.

Amounts are decimal strings. Never coerce uint256 amounts into JavaScript numbers. Claims contain evidence_ids linking to decoded.evidence or exposure.evidence entries. Coverage and numerical risk are separate. Original reports remain immutable snapshots; requesting a new analysis revalidates a cached block hash before reuse.

## Agent output

`interpretation` always carries a briefing when the pipeline completes:

| Field | Meaning |
| --- | --- |
| `author` | `model` when the AI wrote the briefing; `baseline` when the deterministic rules did |
| `reason` | Why the baseline was used, e.g. "No model configured." or a classified provider failure |
| `result.summary`, `important_findings`, `uncertainties` | Code-written claims, each with `evidence_ids` |
| `result.actions` | `{permission_id, action, reasons}`; action is `consider_revoking`, `verify_spender` or `review_upgrade_control` |
| `investigation` | Planner kind, rounds, tool calls, and the claims, evidence and coverage the tools produced |
| `trace` | Ordered steps: `actor` (planner, tool, reporter, validator), `status`, `detail`, `duration_ms`, `claim_ids` |
| `llm_calls`, `duration_ms` | Model calls attempted, including failed ones, and latency of the agent run |

Investigation evidence lives in `interpretation.investigation.evidence`; claim citations may point there as well as into `decoded.evidence` and `exposure.evidence`.

## Exposure snapshots

Schema 1.1.0+ reports include exposure: permissions (each with the granting `owner_role` from 1.2.0), current-state observations, coverage and checked time. Existing 1.0.0 reports may have exposure=null. POST /analyses reuses a five-minute UTC snapshot bucket; after it changes, a new job/report is created. GET never mutates a saved report. Status and permission_active are deterministic and independent of historical risk. See [exposure contracts](exposure.md).

## Pre-sign check

```json
{
  "chain": "ethereum",
  "kind": "transaction",
  "tx": {"from": "0x…", "to": "0x…", "value": "0", "data": "0x095ea7b3…"},
  "user_request": "approve 100 USDC for Uniswap"
}
```

`kind` is `transaction` (needs `tx`), `typed_data` (needs `owner` and `typed_data`, EIP-712 JSON) or `message` (needs `message`, text or 0x-hex). `user_request` is optional, up to 500 characters, and must be the words of the person who will sign: a plain, exact payment request can clear the warning about paying it. The answer is the report described in [the pre-sign design](presign.md#output), returned directly, not as a job. For transactions, `simulation` lists the signer's measured balance changes. No model is called: the request is read by the rule-based reader. Each client gets 60 checks an hour by default (three times `TRACEINTEL_REQUESTS_PER_HOUR`); a check that cannot finish in 25 seconds returns 503. 422 for a missing or malformed payload, 413 above 64 KB.
