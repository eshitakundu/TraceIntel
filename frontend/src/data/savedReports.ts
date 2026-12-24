import approvalFixture from "../../e2e/fixtures/exposure-report.json";
import liveFixture from "../../e2e/fixtures/live-approval-report.json";
import type { Report, Transaction } from "../types/report";

export type SavedExampleId = "live" | "approval" | "monad";

const approval = structuredClone(approvalFixture) as unknown as Report;
approval.id = "saved-approval";

const live = { ...(liveFixture as unknown as Report), id: "saved-live" };

function recordedReport(
  id: Exclude<SavedExampleId, "live" | "approval">,
  chain: string,
  explorerUrl: string,
  transaction: Omit<Transaction, "arguments_json" | "evidence_ids">,
): Report {
  const report = structuredClone(approval) as Report;
  report.id = "saved-" + id;
  report.chain = chain;
  report.transaction_hash = transaction.hash;
  report.explorer_url = explorerUrl;
  report.exposure = null;
  report.decoded = {
    transaction: { ...transaction, arguments_json: null, evidence_ids: [] },
    movements: [],
    approvals: [],
    evidence: [],
    coverage: [],
  };
  report.contracts = [];
  report.coverage = [
    {
      area: "Recorded transaction",
      status: "available",
      reason: "Loaded from the repository's recorded chain fixture.",
    },
    {
      area: "Current exposure",
      status: "unavailable",
      reason: "A live RPC check requires the backend.",
    },
  ];
  report.risk = {
    version: "saved-demo",
    score: 0,
    level: "low",
    signals: [],
    interpretation:
      "No historical risk rule fired in the evidence bundled with this recorded example.",
  };
  report.interpretation = {
    status: "offline replay",
    model: null,
    author: null,
    reason:
      "Offline replay of recorded evidence. The agent did not run, so this report has no agent trace.",
    result: {
      summary: [
        {
          id: "saved-summary",
          text: "This report replays recorded transaction evidence locally while the live analysis service is unavailable.",
          evidence_ids: [],
        },
      ],
      important_findings: [],
      uncertainties: [
        {
          id: "saved-live-gap",
          text: "Current on-chain exposure was not refreshed in this offline replay.",
          evidence_ids: [],
        },
      ],
      recommended_checks: ["compare_explorer"],
      actions: [],
    },
    investigation: null,
    trace: [],
    llm_calls: 0,
    duration_ms: 0,
  };
  return report;
}

const reports: Record<SavedExampleId, Report> = {
  live,
  approval,
  monad: recordedReport(
    "monad",
    "monad",
    "https://monadscan.com/tx/0x3284afdd9fe66c9d0832cf640c1dd0da02ea9e990ffc091503d13d533fad7c2c",
    {
      hash: "0x3284afdd9fe66c9d0832cf640c1dd0da02ea9e990ffc091503d13d533fad7c2c",
      sender: "0x6f49a8f621353f12378d0046e7d7e4b9b249dc9e",
      recipient: "0x0000000000000000000000000000000000001000",
      created_contract: null,
      nonce: 71833991,
      value_wei: "18000000000000000000",
      gas_used: 0,
      gas_price_wei: "0",
      gas_fee_wei: "0",
      block_number: 105536115,
      block_hash:
        "0x23ac62d920998eaa0f622fed6251869d90f0cb6169497db3524874e5406ad7e3",
      timestamp: 1789627186,
      status: "success",
      function: null,
      selector: "0x791bdcf3",
      calldata:
        "0x791bdcf30000000000000000000000009e7316c70cd48a89cde17fb724c508f1d51e145b",
    },
  ),
};

export const savedExampleNames: Record<SavedExampleId, string> = {
  live: "Approval that is still live",
  approval: "Approval activity",
  monad: "Monad recorded transaction",
};

export function isSavedExampleId(value: string): value is SavedExampleId {
  return value === "live" || value === "approval" || value === "monad";
}

export function getSavedReport(id: string): Report | null {
  return isSavedExampleId(id) ? reports[id] : null;
}
