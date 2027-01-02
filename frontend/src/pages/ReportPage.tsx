import Plate from "../components/Plate";
import { useEffect, useState } from "react";
import { useActiveSection } from "../hooks/useActiveSection";
import type { useHealth } from "../hooks/useHealth";
import BackendStatus from "../components/BackendStatus";
import { Link, useParams, useOutletContext } from "react-router-dom";
import { getReport } from "../api/analysis";
import type { Report } from "../types/report";
import { getSavedReport } from "../data/savedReports";
import EvidenceLinks from "../components/EvidenceLinks";
import ExposurePanel, { ExposureMetrics } from "../components/ExposurePanel";
import AgentBriefing from "../components/AgentBriefing";
import AgentTrace from "../components/AgentTrace";
import {
  Approvals,
  AssetMovements,
  Contracts,
  CoverageSection,
  RawEvidence,
  RiskEvidence,
} from "../components/ReportSections";
import { revealEvidence } from "../components/revealEvidence";
import { formatUnits } from "../api/format";

const sections = [
  "exposure",
  "interpretation",
  "overview",
  "movements",
  "approvals",
  "contracts",
  "risk",
  "coverage",
  "evidence",
] as const;
const sectionNames: Record<string, string> = {
  exposure: "Then → Now",
  interpretation: "How it was checked",
  overview: "What happened",
  movements: "Movements",
  approvals: "Approvals",
  contracts: "Contracts",
  risk: "Risk when signed",
  coverage: "Coverage",
  evidence: "Raw evidence",
};
export default function ReportPage() {
  const { id = "" } = useParams();
  const savedId = id.startsWith("saved-") ? id.slice(6) : "";
  const savedReport = getSavedReport(savedId);
  const { state } = useOutletContext<ReturnType<typeof useHealth>>();
  const [report, setReport] = useState<Report | null>(savedReport);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState("");
  const active = useActiveSection(sections, report !== null);
  useEffect(() => {
    if (savedReport) {
      setReport(savedReport);
      setError("");
      return;
    }
    if (state !== "connected") return;
    const controller = new AbortController();
    getReport(id, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setReport(value);
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setError(
            error instanceof Error ? error.message : "Report unavailable.",
          );
      });
    return () => controller.abort();
  }, [id, savedReport, state]);
  // A shared link opens its section or evidence record, even inside a collapsed list.
  useEffect(() => {
    if (!report || !location.hash) return;
    let target: string;
    try {
      target = decodeURIComponent(location.hash.slice(1));
    } catch {
      return; // A mangled link still shows the report.
    }
    if (target.startsWith("evidence-"))
      revealEvidence(target.slice("evidence-".length));
    document.getElementById(target)?.scrollIntoView({ block: "start" });
  }, [report]);
  if (!savedReport && state !== "connected")
    return (
      <section className="document trace-light-page live-analysis">
        <BackendStatus />
      </section>
    );
  if (error)
    return (
      <section className="document trace-light-page missing-page">
        <Plate show="plinth">
          <h1>Report unavailable</h1>
        </Plate>
        <p role="alert">{error}</p>
        <Link to="/">Return to workspace</Link>
      </section>
    );
  if (!report)
    return (
      <section className="document trace-light-page route-loading">
        <p role="status">Loading stored report…</p>
      </section>
    );
  const tx = report.decoded.transaction;
  const native = report.chain === "monad" ? "MON" : "ETH";
  const coverage = [
    ...report.coverage,
    ...(report.interpretation.investigation?.coverage ?? []),
  ];
  async function copyLink() {
    try {
      await navigator.clipboard.writeText(location.href);
      setCopied("Link copied");
    } catch {
      setCopied("Copy this page URL from your address bar.");
    }
  }
  function downloadSavedReport() {
    if (!savedReport) return;
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(savedReport, null, 2)], {
        type: "application/json",
      }),
    );
    const link = document.createElement("a");
    link.href = url;
    link.download = savedReport.id + ".json";
    link.click();
    URL.revokeObjectURL(url);
  }
  return (
    <div
      className={
        "report-page trace-light-page" +
        (savedReport ? " recorded-report-page" : "")
      }
    >
      <Plate show="key">
        <h1>Transaction report.</h1>
      </Plate>
      <div className="report-topline">
        <Link to="/">← New analysis</Link>
        <span className="label">
          {savedReport ? "Recorded example" : "Saved report"}
        </span>
      </div>
      <section className="report-header">
        <div>
          <p className="lead">
            What it allowed then, and what it still allows now.
          </p>
          <code className="hash">{report.transaction_hash}</code>
          <div className="report-meta">
            <span
              className={
                "badge " + (tx.status === "success" ? "success" : "high")
              }
            >
              {tx.status}
            </span>
            <span className="chain">{report.chain}</span>
            <span>Block {tx.block_number.toLocaleString()}</span>
            <span>{new Date(tx.timestamp * 1000).toLocaleString()}</span>
          </div>
        </div>
      </section>
      <AgentBriefing report={report} />
      <ExposureMetrics report={report} />
      <div className="report-actions">
        <a
          className="button secondary"
          href={report.explorer_url}
          target="_blank"
          rel="noreferrer"
        >
          Open in explorer ↗
        </a>
        <button className="secondary" onClick={() => void copyLink()}>
          Copy link
        </button>
        {savedReport ? (
          <button className="secondary" onClick={downloadSavedReport}>
            Download JSON ↓
          </button>
        ) : (
          <a
            className="button"
            href={"/api/v1/reports/" + report.id + "/download"}
          >
            Download JSON ↓
          </a>
        )}
        <span role="status">{copied}</span>
      </div>
      <div className="report-layout">
        <nav className="report-nav" aria-label="Report sections">
          {sections.map((section) => (
            <a
              href={"#" + section}
              key={section}
              className={active === section ? "active" : undefined}
              aria-current={active === section ? "true" : undefined}
            >
              {sectionNames[section] ?? section}
            </a>
          ))}
        </nav>
        <div className="report-content">
          <ExposurePanel report={report} />
          <AgentTrace report={report} />
          <section className="report-section" id="overview">
            <div className="section-heading">
              <h2>What happened</h2>
              <span className="label">DETERMINISTIC FACTS</span>
            </div>
            <p>
              The transaction{" "}
              {tx.status === "success" ? "executed successfully" : "failed"}.{" "}
              {tx.recipient
                ? "It called or transferred value to the recipient shown below."
                : "It attempted contract creation."}
            </p>
            <dl>
              <dt>Sender</dt>
              <dd className="hash">{tx.sender}</dd>
              <dt>Recipient</dt>
              <dd className="hash">
                {tx.recipient ??
                  tx.created_contract ??
                  "Contract creation failed"}
              </dd>
              <dt>Function candidate</dt>
              <dd>
                {tx.function ??
                  (tx.selector
                    ? "Unresolved selector " + tx.selector
                    : "No function selector")}
              </dd>
              <dt>Value sent</dt>
              <dd className="hash" title={tx.value_wei + " wei"}>
                {formatUnits(tx.value_wei, 18)} {native}
              </dd>
              <dt>Gas</dt>
              <dd title={tx.gas_fee_wei + " wei"}>
                {tx.gas_used.toLocaleString()} units ·{" "}
                {formatUnits(tx.gas_fee_wei, 18)} {native} fee
              </dd>
              <dt>Nonce</dt>
              <dd>{tx.nonce}</dd>
            </dl>
            {tx.arguments_json && (
              <details>
                <summary>Decoded calldata arguments</summary>
                <pre className="argument-json">
                  {JSON.stringify(JSON.parse(tx.arguments_json), null, 2)}
                </pre>
              </details>
            )}
            <EvidenceLinks ids={tx.evidence_ids} />
          </section>
          <AssetMovements report={report} />
          <Approvals report={report} />
          <Contracts report={report} />
          <RiskEvidence report={report} />
          <CoverageSection coverage={coverage} />
          <RawEvidence report={report} />
          <p className="note">
            Created {new Date(report.created_at).toLocaleString()} · Schema{" "}
            {report.schema_version} · Stored report
          </p>
        </div>
      </div>
    </div>
  );
}
