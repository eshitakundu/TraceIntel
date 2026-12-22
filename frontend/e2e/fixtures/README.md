# Browser fixture provenance

`exposure-report.json` is an immutable schema 1.2.0 report captured from production (traceintel.eshita.dev) for the real Ethereum approval sample `0xe7ac5477…645f` on 2026-10-13. Its briefing was written by the model, and its trace records the validator rejecting the model's first answer (an empty summary) and accepting the repaired one. It contains public transaction evidence, block-pinned current state and the agent's investigation; no provider credentials. Recorded values are not promised to remain current.

`live-approval-report.json` is a report for the real Ethereum approval `0x9f977026…ca3d`, captured on 2026-12-16 by running the pipeline locally against a public RPC with no model, so its briefing is rule-based. The homepage card quotes it and the first example replays it offline.

Browser tests use them offline so CI spends no RPC or model budget. The unavailable-state test alters a copy to exercise failure presentation. Live verification remains a separate opt-in test.

`presign-mismatch.json` is the pre-sign API's answer, captured on 2026-12-22 against Ethereum mainnet with no model, for the page's "Pays someone other than you asked" example: a USDC `transfer` to one address while the request names another. The signer and both recipients are placeholder addresses.
