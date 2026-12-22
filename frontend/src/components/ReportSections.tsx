import { formatUnits } from "../api/format";
import type { Coverage, Report, RiskSignal } from "../types/report";
import Capped from "./Capped";
import EvidenceLinks from "./EvidenceLinks";

const short = (value: string) =>
  value.length > 20 ? value.slice(0, 8) + "…" + value.slice(-6) : value;

function Address({ value }: { value: string }) {
  return (
    <code className="address" title={value}>
      {short(value)}
    </code>
  );
}

/** Symbols and decimals the decoded transfers already established, by token address. */
function tokenLabels(report: Report) {
  const labels = new Map<string, { symbol: string; decimals: number | null }>();
  for (const movement of report.decoded.movements)
    if (movement.symbol)
      labels.set(movement.token.toLowerCase(), {
        symbol: movement.symbol,
        decimals: movement.decimals,
      });
  return labels;
}

export function AssetMovements({ report }: { report: Report }) {
  const movements = report.decoded.movements;
  return (
    <section className="report-section" id="movements">
      <h2>
        Asset movements <span className="count">{movements.length}</span>
      </h2>
      {movements.length ? (
        <Capped total={movements.length} limit={8} noun="movements">
          {(hidden) => (
            <div className="table-scroll">
              <table className="compact-table">
                <thead>
                  <tr>
                    <th>Asset</th>
                    <th>From → To</th>
                    <th className="numeric">Quantity</th>
                    <th>
                      <span className="visually-hidden">Evidence</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {movements.map((movement, index) => (
                    <tr key={index} hidden={hidden(index)}>
                      <td>
                        <strong>
                          {movement.symbol || short(movement.token)}
                        </strong>{" "}
                        <small>
                          {movement.standard}
                          {movement.token_id &&
                            " · #" + short(movement.token_id)}
                        </small>
                      </td>
                      <td className="flow" data-label="From → To">
                        <Address value={movement.sender} /> →{" "}
                        <Address value={movement.recipient} />
                      </td>
                      <td
                        className="numeric"
                        data-label="Quantity"
                        title={
                          movement.decimals === null
                            ? "Raw units: decimals unknown"
                            : movement.decimals + " decimals"
                        }
                      >
                        {formatUnits(movement.amount_raw, movement.decimals)}
                      </td>
                      <td>
                        <EvidenceLinks ids={movement.evidence_ids} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Capped>
      ) : (
        <p className="empty">
          No completed asset movements identified in the available evidence.
        </p>
      )}
      <p className="note">
        Exact quantities, in the token's own decimals (raw units when they are
        unknown). Internal ETH movements need tracing and are not listed.
      </p>
    </section>
  );
}

const roleText = {
  sender: "The sender",
  called_contract: "Called contract",
  other: "Another contract",
} as const;

export function Approvals({ report }: { report: Report }) {
  const labels = tokenLabels(report);
  // The sender's own grants first: they are the ones a revoke can act on.
  const approvals = [...report.decoded.approvals].sort(
    (a, b) =>
      Number(b.owner_role === "sender") - Number(a.owner_role === "sender"),
  );
  return (
    <section className="report-section" id="approvals">
      <h2>
        Approvals <span className="count">{approvals.length}</span>
      </h2>
      {approvals.length ? (
        <Capped total={approvals.length} limit={6} noun="approvals">
          {(hidden) => (
            <div className="table-scroll">
              <table className="compact-table">
                <thead>
                  <tr>
                    <th>Granted by</th>
                    <th>Token</th>
                    <th>Spender</th>
                    <th className="numeric">Amount</th>
                    <th>
                      <span className="visually-hidden">Evidence</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {approvals.map((approval, index) => {
                    const label = labels.get(approval.token.toLowerCase());
                    return (
                      <tr key={index} hidden={hidden(index)}>
                        <td data-label="Granted by">
                          {approval.owner_role ? (
                            <span
                              className={"role role-" + approval.owner_role}
                            >
                              {roleText[approval.owner_role]}
                            </span>
                          ) : null}{" "}
                          <Address value={approval.owner} />
                        </td>
                        <td data-label="Token">
                          {label ? (
                            <strong title={approval.token}>
                              {label.symbol}
                            </strong>
                          ) : (
                            <Address value={approval.token} />
                          )}{" "}
                          <small>{approval.standard}</small>
                        </td>
                        <td data-label="Spender">
                          <Address value={approval.spender} />
                        </td>
                        <td className="numeric" data-label="Amount">
                          {approval.unlimited ? (
                            <span className="badge high">Unlimited</span>
                          ) : approval.amount_raw === "0" ? (
                            <span className="badge">Revoked</span>
                          ) : (
                            formatUnits(
                              approval.amount_raw,
                              label?.decimals ?? null,
                            )
                          )}
                        </td>
                        <td>
                          <EvidenceLinks ids={approval.evidence_ids} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Capped>
      ) : (
        <p className="empty">No supported approval events identified.</p>
      )}
      <p className="note">
        What this transaction granted. Whether each grant is still active is
        under Then → Now.
      </p>
    </section>
  );
}

export function Contracts({ report }: { report: Report }) {
  const contracts = report.contracts;
  return (
    <section className="report-section" id="contracts">
      <h2>
        Contracts <span className="count">{contracts.length}</span>
      </h2>
      {contracts.length ? (
        <Capped total={contracts.length} limit={6} noun="contracts">
          {(hidden) => (
            <div className="table-scroll">
              <table className="compact-table">
                <thead>
                  <tr>
                    <th>Address</th>
                    <th>Kind</th>
                    <th>Source</th>
                    <th>Proxy</th>
                    <th>Implementation</th>
                    <th>
                      <span className="visually-hidden">Evidence</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {contracts.map((contract, index) => (
                    <tr key={contract.address} hidden={hidden(index)}>
                      <td>
                        {contract.name && <strong>{contract.name} </strong>}
                        <Address value={contract.address} />
                      </td>
                      <td data-label="Kind">
                        {contract.kind === "delegated_eoa"
                          ? "EIP-7702 account"
                          : contract.kind.replace("_", " ")}
                      </td>
                      <td data-label="Source">{contract.verification}</td>
                      <td data-label="Proxy">
                        {contract.proxy.replace("_", " ")}
                      </td>
                      <td data-label="Implementation">
                        {contract.implementation ? (
                          <Address value={contract.implementation} />
                        ) : (
                          <span className="muted">none found</span>
                        )}
                        {contract.state === "current" && (
                          <small title="The provider no longer serves state at the transaction's block.">
                            {" "}
                            read at latest block
                          </small>
                        )}
                      </td>
                      <td>
                        <EvidenceLinks ids={contract.evidence_ids} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Capped>
      ) : (
        <p className="empty">No contract addresses to inspect.</p>
      )}
    </section>
  );
}

const severityOrder = ["critical", "high", "medium", "low", "info"];

/** One row per rule: repeated findings of the same rule are one finding seen N times. */
function groupSignals(signals: RiskSignal[]) {
  const groups = new Map<string, RiskSignal[]>();
  for (const signal of signals)
    groups.set(signal.code, [...(groups.get(signal.code) ?? []), signal]);
  return [...groups.values()]
    .map((items) => ({
      first: items[0],
      count: items.length,
      reasons: [...new Set(items.map((item) => item.reason))],
      evidence: [...new Set(items.flatMap((item) => item.evidence_ids))],
    }))
    .sort(
      (a, b) =>
        severityOrder.indexOf(a.first.severity) -
        severityOrder.indexOf(b.first.severity),
    );
}

export function RiskEvidence({ report }: { report: Report }) {
  const groups = groupSignals(report.risk.signals);
  return (
    <section className="report-section" id="risk">
      <h2>
        Risk when signed <span className="count">{groups.length}</span>
      </h2>
      {groups.length ? (
        <ul className="signal-list">
          {groups.map(({ first, count, reasons, evidence }) => (
            <li key={first.code}>
              <span className={"severity " + first.severity}>
                {first.severity}
              </span>
              <div>
                <h3>
                  {first.title}
                  {count > 1 && <span className="times"> ×{count}</span>}
                </h3>
                <p>
                  {first.description}
                  <EvidenceLinks ids={evidence} />
                </p>
                <details>
                  <summary>Why this triggered</summary>
                  <ul>
                    {reasons.map((reason) => (
                      <li key={reason}>{reason}</li>
                    ))}
                  </ul>
                  <code>
                    {first.code} · {first.source}
                  </code>
                </details>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">No risk indicators in the original transaction.</p>
      )}
      <p className="note">
        Indicators in the transaction as signed; the level is the most severe
        one. A repeated rule counts once. Rules v{report.risk.version}.
      </p>
    </section>
  );
}

const coverageOrder: Coverage["status"][] = [
  "unavailable",
  "partial",
  "available",
  "not_applicable",
];

export function CoverageSection({ coverage }: { coverage: Coverage[] }) {
  const sorted = [...coverage].sort(
    (a, b) => coverageOrder.indexOf(a.status) - coverageOrder.indexOf(b.status),
  );
  const counts = coverageOrder
    .map((status) => ({
      status,
      count: coverage.filter((item) => item.status === status).length,
    }))
    .filter((item) => item.count);
  const gaps = coverage.filter(
    (item) => item.status === "partial" || item.status === "unavailable",
  ).length;
  return (
    <section className="report-section" id="coverage">
      <h2>Coverage and limits</h2>
      <p className="coverage-summary">
        <strong>
          {gaps
            ? gaps + " of " + coverage.length + " checks are incomplete."
            : "Every configured check completed."}
        </strong>{" "}
        {gaps
          ? "Missing information never counts as safe."
          : "Coverage is not a safety guarantee."}
      </p>
      <p className="coverage-counts">
        {counts.map(({ status, count }) => (
          <span key={status}>
            <span className={"badge " + status}>
              {status.replace("_", " ")}
            </span>{" "}
            {count}
          </span>
        ))}
      </p>
      <Capped total={sorted.length} limit={6} noun="checks">
        {(hidden) =>
          sorted.map((item, index) => (
            <div className="coverage-row" key={index} hidden={hidden(index)}>
              <span className={"badge " + item.status}>
                {item.status.replace("_", " ")}
              </span>
              <div>
                <code className="hash">{item.area}</code>
                <p>{item.reason}</p>
              </div>
            </div>
          ))
        }
      </Capped>
    </section>
  );
}

export function RawEvidence({ report }: { report: Report }) {
  const items = [
    ...report.decoded.evidence,
    ...(report.exposure?.evidence ?? []),
    ...(report.interpretation.investigation?.evidence ?? []),
  ];
  return (
    <section className="report-section" id="evidence">
      <h2>
        Raw evidence <span className="count">{items.length}</span>
      </h2>
      <p className="section-intro">
        Every number and sentence above cites one of these records. Each opens
        to the exact data read from the chain or a provider.
      </p>
      <Capped total={items.length} limit={10} noun="records">
        {(hidden) =>
          items.map((evidence, index) => (
            <details
              className="raw-evidence"
              id={"evidence-" + evidence.id}
              key={evidence.id}
              hidden={hidden(index)}
            >
              <summary>
                <span>{evidence.description}</span>
                <code>{evidence.id.split(":").slice(2).join(":")}</code>
              </summary>
              <p>{evidence.source}</p>
              <pre>
                {JSON.stringify(JSON.parse(evidence.data_json), null, 2)}
              </pre>
            </details>
          ))
        }
      </Capped>
    </section>
  );
}
