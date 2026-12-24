# NOOA integration

[NOOA](https://pypi.org/project/nooa/) (NVIDIA's agent framework, pinned at 0.0.10 in `uv.lock`) provides the model calls behind the four model-backed roles: the web app's `Investigator` planner and `Reporter`, and the pre-sign check's `RequestReader` and `PresignExplainer`. All use `PredictStrategy`, which turns a typed Python method signature into a JSON-schema-constrained request and validates the response against the return type.

| Role | Signature | Output |
| --- | --- | --- |
| `Investigator.plan` | permissions, findings so far, calls already run, budget | `PlanStep`: up to 4 `ToolCall(tool, permission_id)` and `done` |
| `Reporter.brief` | the full claim catalog, actionable permission IDs, validator feedback | `ReportDraft`: claim IDs for summary, findings and uncertainties; actions with cited IDs; checks |
| `RequestReader.read` | the user's request, grounding feedback | `Expectation`: action, addresses, amount, asset, minimum price |
| `PresignExplainer.explain` | the verdict, the claim catalog, validator feedback | `ReportDraft`, claim IDs only |

`PredictStrategy` gets `max_retries=2`, so a malformed or schema-invalid response gets one retry with NOOA's own error feedback. Grounding problems (unknown IDs, out-of-scope actions) are caught by TraceIntel's validator, which gives one repair with precise feedback (the planner gets none: its invalid calls are dropped). Output is capped at 400–700 tokens because the model returns IDs or short fields, not prose.

## Configuration

`OPENROUTER_API_KEY` and `OPENROUTER_MODEL` (or their `TRACEINTEL_OPENROUTER_*` aliases) enable the model roles. The client adds the LiteLLM `openrouter/` routing prefix to the configured model, so `openrouter/auto` becomes `openrouter/openrouter/auto`. For NVIDIA's hosted models set `LLM_PROVIDER=nvidia_nim`, `NVIDIA_API_KEY` and `NVIDIA_MODEL` instead; reasoning is switched off there unless `LLM_THINKING=true`. Each model call has a 30-second timeout with provider retries disabled. `TRACEINTEL_DAILY_LLM_ANALYSES` caps how many web analyses may use the model each day.

Pin a model with reliable structured (JSON schema) output rather than relying on automatic routing, and compare candidates with `scripts/verify_nooa_live.py` before switching. When the model is missing, fails or exceeds the daily budget, the deterministic baseline runs instead, and the report names the reason, for example "Model unavailable: the provider rejected the API key (AuthenticationError)".

## Testing without a provider

`nooa.unifiedllm.fake.FakeLLMClient` accepts a list of scripted responses. The evaluation suite uses it to replay multi-turn trajectories (plans, invalid calls, invented claims, repairs) without network access. See [the agent design](agents.md) and [evaluations](../evals/README.md).

## Platform note

NOOA imports `fcntl` and registers a `SIGUSR2` handler at import time, so the web backend runs on Linux and macOS but not natively on Windows. Use WSL or Docker on Windows. The frontend, the MCP server and the signing guard run anywhere; on Windows the last two use rules only.
