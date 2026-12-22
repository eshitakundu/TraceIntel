/** The pre-sign check's request and report, as POST /api/v1/presign returns them. */

export type Verdict = "allow" | "warn" | "block";
export type PayloadKind = "transaction" | "typed_data" | "message";

export interface UnsignedTx {
  from: string;
  to: string;
  data: string;
  value: string;
}

export interface PresignRequest {
  chain: string;
  kind: PayloadKind;
  tx?: UnsignedTx;
  owner?: string;
  typed_data?: Record<string, unknown>;
  message?: string;
  user_request?: string;
}

export interface PresignReason {
  rule: string;
  severity: Verdict;
  text: string;
  permission_id: string | null;
  claim_ids: string[];
}

export interface PresignClaim {
  id: string;
  text: string;
  evidence_ids: string[];
}

export interface PresignEvidence {
  id: string;
  source: string;
  description: string;
  data: unknown;
}

export interface PresignReport {
  verdict: Verdict;
  headline: string;
  chain: string;
  source: "transaction" | "signature" | "message";
  function: string | null;
  reasons: PresignReason[];
  claims: PresignClaim[];
  evidence: PresignEvidence[];
  coverage_gaps: string[];
  block: { number: number; hash: string; timestamp: number } | null;
  checks: {
    name: string;
    permission_id: string | null;
    status: string;
    duration_ms: number;
  }[];
  request: {
    author: "model" | "baseline";
    reason: string | null;
  } | null;
  duration_ms: number;
  note: string;
}
