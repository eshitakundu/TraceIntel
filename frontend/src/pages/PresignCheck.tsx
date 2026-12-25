import { useEffect, useRef, useState, type FormEvent } from "react";
import { useOutletContext } from "react-router-dom";
import { checkBeforeSigning, isTemporaryApiError } from "../api/analysis";
import { waitForReadiness } from "../api/readiness";
import SimulationPanel from "../components/SimulationPanel";
import Stamp from "../components/Stamp";
import { presignExamples, type PresignExample } from "../data/presignExamples";
import type { useHealth } from "../hooks/useHealth";
import type {
  PayloadKind,
  PresignReport,
  PresignRequest,
  Verdict,
} from "../types/presign";

const kinds: { value: PayloadKind; label: string; hint: string }[] = [
  {
    value: "transaction",
    label: "Transaction",
    hint: "eth_sendTransaction: from, to, value and calldata.",
  },
  {
    value: "typed_data",
    label: "Typed data",
    hint: "eth_signTypedData_v4: permits, Permit2, Seaport orders.",
  },
  {
    value: "message",
    label: "Message",
    hint: "personal_sign or eth_sign: text or 0x-hex.",
  },
];

const verdictCopy: Record<Verdict, { word: string; advice: string }> = {
  allow: {
    word: "Allow",
    advice: "No permission risk found, and nothing is sent to anyone else.",
  },
  warn: {
    word: "Warn",
    advice: "Ask the owner first, and show them the reasons below.",
  },
  block: { word: "Block", advice: "Do not sign this." },
};

const severityBadge: Record<Verdict, string> = {
  allow: "success",
  warn: "moderate",
  block: "high",
};

const ADDRESS = /^0x[0-9a-fA-F]{40}$/;

/** Claims v0, v1… restate the reasons, and sim the balance changes; both have their own list. */
const restatesReason = (id: string) => /^v\d+$/.test(id) || id === "sim";

function headlineText(report: PresignReport) {
  return report.headline
    .replace(/^(ALLOW|WARN|BLOCK):\s*/, "")
    .replace(/^Do not sign:\s*/, "");
}

export default function PresignCheck() {
  const { state, retry, markUnavailable } =
    useOutletContext<ReturnType<typeof useHealth>>();
  const [kind, setKind] = useState<PayloadKind>("transaction");
  const [chain, setChain] = useState("ethereum");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [value, setValue] = useState("0");
  const [data, setData] = useState("");
  const [owner, setOwner] = useState("");
  const [typedData, setTypedData] = useState("");
  const [message, setMessage] = useState("");
  const [userRequest, setUserRequest] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [report, setReport] = useState<PresignReport | null>(null);
  const pending = useRef<AbortController | null>(null);
  const result = useRef<HTMLElement | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  function build(): PresignRequest | string {
    const base = {
      chain,
      kind,
      user_request: userRequest.trim() || undefined,
    };
    if (kind === "transaction") {
      if (!ADDRESS.test(from.trim()) || !ADDRESS.test(to.trim()))
        return "From and To must be 0x-prefixed, 40-digit addresses.";
      if (!/^\d+$/.test(value.trim()))
        return "Value is a whole number of wei, for example 0.";
      if (!/^0x([0-9a-fA-F]{2})*$/.test(data.trim()))
        return "Data is 0x-prefixed hex calldata; use 0x for a plain transfer.";
      return {
        ...base,
        tx: {
          from: from.trim(),
          to: to.trim(),
          value: value.trim(),
          data: data.trim(),
        },
      };
    }
    if (kind === "typed_data") {
      if (!ADDRESS.test(owner.trim()))
        return "Signer must be a 0x-prefixed, 40-digit address.";
      try {
        const parsed: unknown = JSON.parse(typedData);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
          return "Typed data must be a JSON object with domain, types, primaryType and message.";
        return {
          ...base,
          owner: owner.trim(),
          typed_data: parsed as Record<string, unknown>,
        };
      } catch {
        return "Typed data is not valid JSON.";
      }
    }
    if (!message) return "Enter the message to be signed.";
    return { ...base, message };
  }

  async function run(body: PresignRequest) {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    setReport(null);
    let reached = false;
    try {
      await waitForReadiness(controller.signal, () => {});
      if (controller.signal.aborted) return;
      reached = true;
      const next = await checkBeforeSigning(body, controller.signal);
      setReport(next);
      requestAnimationFrame(() =>
        result.current?.scrollIntoView({ block: "start", behavior: "smooth" }),
      );
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (!reached) markUnavailable();
      if (isTemporaryApiError(failure)) retry();
      setError(
        failure instanceof Error ? failure.message : "The check failed.",
      );
    } finally {
      if (pending.current === controller) pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  // A verdict only holds for the exact payload that was checked.
  function clearResult() {
    pending.current?.abort();
    setBusy(false);
    setError("");
    setReport(null);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const body = build();
    if (typeof body === "string") {
      setError(body);
      return;
    }
    void run(body);
  }

  function load(example: PresignExample) {
    setChain("ethereum");
    setKind(example.kind);
    setUserRequest(example.userRequest ?? "");
    if (example.tx) {
      setFrom(example.tx.from);
      setTo(example.tx.to);
      setValue(example.tx.value);
      setData(example.tx.data);
    }
    if (example.message !== undefined) setMessage(example.message);
    void run({
      chain: "ethereum",
      kind: example.kind,
      tx: example.tx,
      message: example.message,
      user_request: example.userRequest,
    });
  }

  const shownClaims =
    report?.claims.filter((claim) => !restatesReason(claim.id)) ?? [];

  return (
    <div className="report-page trace-light-page presign-page">
      <section className="report-header">
        <div>
          <div className="eyebrow">PRE-SIGN CHECK</div>
          <h1>Check before you sign.</h1>
          <p className="report-subtitle">
            Paste what a wallet or an AI agent is about to sign. TraceIntel
            decodes it, simulates it on the current chain, checks every address
            involved, and answers allow, warn or block. Nothing is signed or
            sent.
          </p>
        </div>
      </section>

      <div className="presign-layout">
        <section className="panel presign-form" aria-labelledby="payload-title">
          <div className="section-heading">
            <h2 id="payload-title">Payload</h2>
            <span className="badge read-only">READ-ONLY</span>
          </div>
          <div className="presign-examples">
            <h3>Try an example</h3>
            <ul>
              {presignExamples.map((example) => (
                <li key={example.key}>
                  <button
                    type="button"
                    className="example-link"
                    disabled={busy}
                    onClick={() => load(example)}
                  >
                    <span>{example.label}</span>
                    <span className={"badge " + severityBadge[example.expect]}>
                      {example.expect}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
          <form onSubmit={submit} onChange={clearResult} aria-busy={busy}>
            <fieldset className="presign-kinds" disabled={busy}>
              <legend>What is being signed</legend>
              {kinds.map((item) => (
                <label key={item.value}>
                  <input
                    type="radio"
                    name="kind"
                    value={item.value}
                    checked={kind === item.value}
                    onChange={() => setKind(item.value)}
                  />
                  <span>{item.label}</span>
                </label>
              ))}
            </fieldset>
            <p className="field-hint">
              {kinds.find((item) => item.value === kind)?.hint}
            </p>

            <label className="presign-chain">
              Network
              <select
                value={chain}
                onChange={(event) => setChain(event.target.value)}
                disabled={busy}
              >
                <option value="ethereum">Ethereum</option>
                <option value="monad">Monad</option>
              </select>
            </label>

            {kind === "transaction" && (
              <div className="presign-fields">
                <label>
                  From (signer)
                  <input
                    value={from}
                    onChange={(event) => setFrom(event.target.value)}
                    placeholder="0x…"
                    spellCheck={false}
                    autoComplete="off"
                  />
                </label>
                <label>
                  To
                  <input
                    value={to}
                    onChange={(event) => setTo(event.target.value)}
                    placeholder="0x…"
                    spellCheck={false}
                    autoComplete="off"
                  />
                </label>
                <label>
                  Value (wei)
                  <input
                    value={value}
                    onChange={(event) => setValue(event.target.value)}
                    inputMode="numeric"
                    spellCheck={false}
                    autoComplete="off"
                  />
                </label>
                <label className="wide">
                  Data
                  <textarea
                    value={data}
                    onChange={(event) => setData(event.target.value)}
                    placeholder="0x095ea7b3…"
                    rows={4}
                    spellCheck={false}
                  />
                </label>
              </div>
            )}
            {kind === "typed_data" && (
              <div className="presign-fields">
                <label className="wide">
                  Signer
                  <input
                    value={owner}
                    onChange={(event) => setOwner(event.target.value)}
                    placeholder="0x…"
                    spellCheck={false}
                    autoComplete="off"
                  />
                </label>
                <label className="wide">
                  Typed data (JSON)
                  <textarea
                    value={typedData}
                    onChange={(event) => setTypedData(event.target.value)}
                    placeholder='{"domain": {…}, "types": {…}, "primaryType": "PermitSingle", "message": {…}}'
                    rows={9}
                    spellCheck={false}
                  />
                </label>
              </div>
            )}
            {kind === "message" && (
              <div className="presign-fields">
                <label className="wide">
                  Message
                  <textarea
                    value={message}
                    onChange={(event) => setMessage(event.target.value)}
                    placeholder="Text, or 0x-hex bytes"
                    rows={6}
                    spellCheck={false}
                  />
                </label>
              </div>
            )}

            <label className="presign-request">
              What did you ask for? <span>Optional</span>
              <input
                value={userRequest}
                onChange={(event) => setUserRequest(event.target.value)}
                placeholder="send 50 USDC to 0x…"
                maxLength={500}
                autoComplete="off"
              />
            </label>
            <p className="field-hint">
              Your own words. A payload that clearly does something else is
              blocked, and one that can&apos;t be compared is a warning. A payment is no longer a warning when it is exactly what a plain
              instruction here asks for, such as &ldquo;send 0.5 ETH to 0x&hellip;&rdquo;.
            </p>

            <div className="form-bottom">
              <span>
                {state === "connected"
                  ? "Checked against the live chain."
                  : "The API may need a minute to wake up."}
              </span>
              <button disabled={busy}>
                {busy ? "Checking…" : "Check payload"}
              </button>
            </div>
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
          </form>
        </section>

        <section
          className="presign-result"
          aria-live="polite"
          aria-label="Result"
          ref={result}
        >
          {!report && !busy && (
            <div className="presign-empty">
              <p>The verdict appears here.</p>
              <p>
                Rules decide it from what the payload grants or sends and what
                the chain says about each address. No AI model is used on this
                page.
              </p>
            </div>
          )}
          {busy && (
            <div className="presign-empty" role="status">
              <p>Reading the chain…</p>
            </div>
          )}
          {report && (
            <>
              <div className={"verdict-card " + report.verdict}>
                <Stamp verdict={report.verdict}>
                  {verdictCopy[report.verdict].word}
                </Stamp>
                <p className="verdict-headline">{headlineText(report)}</p>
                <p className="verdict-advice">
                  {verdictCopy[report.verdict].advice}
                </p>
                <p className="verdict-meta">
                  {report.chain}
                  {report.function ? " · " + report.function : ""}
                  {report.block
                    ? " · block " + report.block.number.toLocaleString()
                    : ""}
                  {" · " +
                    (report.duration_ms < 1000
                      ? report.duration_ms + " ms"
                      : (report.duration_ms / 1000).toFixed(1) + " s")}
                </p>
              </div>

              {report.simulation && (
                <SimulationPanel
                  simulation={report.simulation}
                  chain={report.chain}
                />
              )}

              <div className="presign-block">
                <h3>Reasons</h3>
                <ul className="reason-list">
                  {report.reasons.map((reason, index) => (
                    <li key={reason.rule + index}>
                      <span
                        className={"badge " + severityBadge[reason.severity]}
                      >
                        {reason.severity}
                      </span>
                      <div>
                        <p>{reason.text}</p>
                        <code>{reason.rule}</code>
                      </div>
                    </li>
                  ))}
                </ul>
              </div>

              {shownClaims.length > 0 && (
                <div className="presign-block">
                  <h3>What the check found</h3>
                  <ul className="claim-list">
                    {shownClaims.map((claim) => (
                      <li key={claim.id}>{claim.text}</li>
                    ))}
                  </ul>
                </div>
              )}

              {report.coverage_gaps.length > 0 && (
                <div className="presign-block">
                  <h3>Not verified</h3>
                  <ul className="claim-list">
                    {report.coverage_gaps.map((gap) => (
                      <li key={gap}>{gap}</li>
                    ))}
                  </ul>
                </div>
              )}

              {report.checks.length > 0 && (
                <details className="presign-details">
                  <summary>Chain reads ({report.checks.length})</summary>
                  <table>
                    <tbody>
                      {report.checks.map((step, index) => (
                        <tr key={step.name + index}>
                          <td>{step.name}</td>
                          <td>{step.permission_id}</td>
                          <td>{step.status}</td>
                          <td>{step.duration_ms} ms</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </details>
              )}
              <details className="presign-details">
                <summary>Evidence ({report.evidence.length})</summary>
                {report.evidence.map((item) => (
                  <div key={item.id} className="presign-evidence">
                    <p>
                      <code>{item.id}</code> · {item.description}
                    </p>
                    <pre>{JSON.stringify(item.data, null, 2)}</pre>
                  </div>
                ))}
              </details>
              <p className="presign-note">{report.note}</p>
            </>
          )}
        </section>
      </div>
    </div>
  );
}
