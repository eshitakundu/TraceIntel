# Risk methodology v1.2.0

This covers the web app's report on a past transaction. The pre-sign check has [its own rules](presign.md#verdict-rules). Scores describe observed indicators, not maliciousness, loss probability, or safety.

| Rule | Points | Trigger |
|---|---:|---|
| UNLIMITED_TOKEN_APPROVAL | 30 | Sender's ERC20-pattern Approval uses an unlimited sentinel |
| NFT_OPERATOR_APPROVAL | 30 | Sender's ApprovalForAll is true |
| TOKEN_APPROVAL | 10 | Sender's positive finite ERC20-pattern Approval |
| CONTRACT_SPENDER | 10 | Sender granted a permission and the spender has contract bytecode |
| APPROVAL_BY_OTHER_OWNER | 0 | Approvals owned by the called contract or other contracts |
| UNVERIFIED_TARGET | 12 | Successful explorer lookup explicitly reports no source |
| PROXY_DETECTED | 0 | Nonzero EIP-1967 implementation/beacon |
| EXECUTION_STATUS | 0 | Receipt success/failure |

Only approvals whose owner is the transaction sender are scored. Approvals owned by the contract the transaction called (which may be the sender's smart wallet, such as a Safe) or by other contracts acting mid-transaction are reported and checked, but they describe those owners' permissions, not the sender's. An ERC-721 approval grants a permission when the approved address is non-zero; the token ID is not an amount.

Level = the most severe indicator that contributes points: high, moderate (a medium indicator) or low, and minimal when none does. Points are deliberately not added into a 0–100 scale: the rules are not calibrated against each other, so a sum would suggest a precision that does not exist. The API keeps `score` = min(100, sum of the highest points per rule code) for compatibility; the interface no longer shows it. Repeated logs cannot multiply a rule's contribution. No negative weights.

Missing information never subtracts points. Completeness is reported separately and a low observed score with incomplete evidence must not be interpreted as low actual risk. Unknown verification is not labelled unverified.

Failed transactions do not produce completed asset movements or approval events. Gas is charged for failed transactions. ERC721 token IDs are not fungible amounts. Event patterns can be spoofed; decoding does not attest token compliance. Emitted allowance is not necessarily the current allowance.

Contract state is queried at block end, not the exact intra-block execution position. Explorer metadata is current, not historical. Proxy detection covers EIP-1967, not every custom pattern. Without traces, internal native movements and revert information are unavailable. No balance reconciliation or token-price valuation is claimed.

## Current exposure is separate

ERC-20 current-state comparisons do not alter this historical score. See [persistent exposure methodology](exposure.md) for status definitions, pinned current allowance queries, freshness and limitations.
