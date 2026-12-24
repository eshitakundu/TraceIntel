"""Opt-in live evaluation of request matching against a real model (charges apply).

Runs every labelled case in app/evaluation/intent.py three ways: without the request,
with the rule-based reader, and with the configured model reading the request. The chain
is scripted, so only the reader varies. Reports accuracy (overall, plain requests and
paraphrased ones), false relaxations (a warn or block case that came out allow) and
latency, and writes the rows to evals/results/.

    OPENROUTER_API_KEY=... OPENROUTER_MODEL=... \\
        PYTHONPATH=backend uv run python scripts/verify_intent_live.py
"""

import asyncio
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from app.agents.service import model_client
from app.config import Settings
from app.evaluation.intent import INTENT_CASES, run_intent_case, summarise


async def main() -> None:
    settings = Settings()
    if not settings.llm_enabled:
        raise SystemExit(
            "Set OPENROUTER_API_KEY and OPENROUTER_MODEL, or LLM_PROVIDER=nvidia_nim with "
            "NVIDIA_API_KEY and NVIDIA_MODEL, to run the live evaluation."
        )
    runs: dict[str, list[dict[str, object]]] = {"without_request": [], "baseline": [], "model": []}
    for case in INTENT_CASES:
        runs["without_request"].append((await run_intent_case(case, use_request=False))[0])
        runs["baseline"].append((await run_intent_case(case))[0])
        llm = model_client(settings)
        started = time.monotonic()
        try:
            row, report = await run_intent_case(case, llm=llm, settings=settings)
        finally:
            await llm.aclose()
        row["seconds"] = round(time.monotonic() - started, 1)
        row["reading"] = report.request.model_dump(mode="json") if report.request else None
        runs["model"].append(row)
        print(f"{case.name}: model {row['verdict']} (expected {case.verdict}, {row['reader']})")
    seconds = sorted(float(str(r["seconds"])) for r in runs["model"])
    result = {
        "model": settings.llm_model,
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": {name: summarise(rows) for name, rows in runs.items()},
        "model_readings_used": sum(r["reader"] == "model" for r in runs["model"]),
        "median_seconds": seconds[len(seconds) // 2],
        "rows": runs,
    }
    print(json.dumps(result["summary"], indent=2))
    slug = re.sub(r"[^a-z0-9.-]+", "_", f"{settings.llm_provider}_{settings.llm_model}".lower())
    out = Path("evals/results") / f"intent-live-{slug}.json"
    out.write_text(json.dumps(result, indent=2) + "\n")
    print(f"Wrote {out}")


if __name__ == "__main__":
    asyncio.run(main())
