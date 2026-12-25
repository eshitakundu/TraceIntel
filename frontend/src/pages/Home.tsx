import { Link, useOutletContext } from "react-router-dom";
import type { useHealth } from "../hooks/useHealth";
import TransactionForm from "../components/TransactionForm";
import DemoWalkthrough from "../components/DemoWalkthrough";

const signStages = [
  {
    key: "then",
    label: "Your request",
    title: "Send 50 USDC",
    text: "You name the person to pay, in your own words.",
    facts: [
      ["Asset", "USDC"],
      ["Amount", "50"],
      ["To", "0x1111…1111"],
    ],
  },
  {
    key: "now",
    label: "What it would sign",
    title: "Pays someone else",
    text: "The amount is right. The address is not.",
    facts: [
      ["Asset", "USDC"],
      ["Amount", "50"],
      ["To", "0x0000…beef"],
    ],
  },
  {
    key: "decision",
    label: "Decision",
    title: "Block",
    text: "Your request names a different address.",
    facts: [
      ["Method", "Fixed rules"],
      ["Evidence", "Cited"],
      ["Signed", "Nothing"],
    ],
  },
];

const approvalStages = [
  {
    key: "then",
    label: "Approval",
    title: "USDC permission",
    text: "A wallet approved the Aave V3 Pool to spend its USDC.",
    facts: [
      ["Approved", "13 Jan 2024"],
      ["Amount", "Unlimited"],
      ["Spender", "0x8787…a4e2"],
    ],
  },
  {
    key: "now",
    label: "Current state",
    title: "Allowance active",
    text: "Nearly three years later, the pool runs different code.",
    facts: [
      ["Allowance", "Unlimited"],
      ["Balance", "0 USDC"],
      ["Spender", "Upgraded"],
    ],
  },
  {
    key: "decision",
    label: "Decision",
    title: "Consider revoking",
    text: "Any USDC this wallet receives could still be spent.",
    facts: [
      ["Risk", "Moderate"],
      ["Evidence", "Cited"],
      ["Method", "Rule-based"],
    ],
  },
];

const why = [
  {
    signal: "Persistent",
    title: "Approvals don't expire",
    text: "An unlimited approval stays live long after the swap that needed it.",
  },
  {
    signal: "Mutable",
    title: "Spenders can change",
    text: "An upgradeable spender can get new code after you said yes.",
  },
  {
    signal: "Unresolved",
    title: "Explorers show history",
    text: "They show what happened, not what can still move your tokens.",
  },
];

const how = [
  {
    key: "01",
    title: "Decode",
    text: "Reads the approvals and separates yours from contracts' own.",
  },
  {
    key: "02",
    title: "Check today",
    text: "Reads each allowance, balance and spender at one pinned block.",
  },
  {
    key: "03",
    title: "Investigate",
    text: "An agent profiles spenders: upgrades since approval, who controls them.",
  },
  {
    key: "04",
    title: "Advise",
    text: "Revoke, verify or review, with every reason linked to evidence.",
  },
];

const presign = [
  {
    signal: "Block",
    title: "Don't sign",
    text: "The spender is a private key or a contract deployed days ago, a simulation empties the wallet, an NFT is listed for nothing, or the signature is a blind hash.",
  },
  {
    signal: "Warn",
    title: "Ask the owner first",
    text: "Assets go to an address nobody confirmed, the spender is unknown, a swap's rate can't be checked, or a read failed.",
  },
  {
    signal: "Allow",
    title: "Nothing found",
    text: "A published protocol contract, or exactly what the user asked for. A clean simulation alone never earns this.",
  },
];

const different = [
  {
    rule: "Decision",
    title: "Answers “should I revoke?”",
    text: "Not a list of approvals: a cited recommendation for each live permission.",
  },
  {
    rule: "Comparison",
    title: "Notices what changed",
    text: "Compares the spender at approval time with today, including upgrades and single-key control.",
  },
  {
    rule: "Guardrail",
    title: "AI that can't invent facts",
    text: "The model picks from facts written by code. A validator rejects anything else, and a rule-based baseline keeps it honest.",
  },
];

function CaseStages({ stages }: { stages: typeof signStages }) {
  return (
    <ol>
      {stages.map((stage, index) => (
        <li className={stage.key} key={stage.key}>
          <span className="case-count">0{index + 1}</span>
          <div>
            <span>{stage.label}</span>
            <strong>{stage.title}</strong>
            <small>{stage.text}</small>
            <dl>
              {stage.facts.map(([term, value]) => (
                <div key={term}>
                  <dt>{term}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
          </div>
        </li>
      ))}
    </ol>
  );
}

export default function Home() {
  const { state, retry } = useOutletContext<ReturnType<typeof useHealth>>();
  return (
    <>
      <section className="hero home-hero">
        <div className="hero-meta">
          <span>Open-source guardrail for AI agents with wallets</span>
          <span role="status" className={"connection-pill " + state}>
            {state === "connected"
              ? "Live analysis ready"
              : state === "checking"
                ? "Checking live analysis…"
                : state === "waking"
                  ? "Live analysis waking…"
                  : "Recorded demo available"}
            {state === "unavailable" && <button onClick={retry}>Retry</button>}
          </span>
        </div>
        <h1>What is your agent about to sign?</h1>
        <div className="hero-brief">
          <p>
            TraceIntel reads a transaction, permit or message before it is
            signed, compares it with what you asked for, and answers allow, warn
            or block.
          </p>
          <div className="hero-actions">
            <Link className="button" to="/check">
              Try the pre-sign check
            </Link>
            <a className="hero-text-link" href="#approvals">
              Check an old approval
            </a>
          </div>
        </div>
        <div className="case-file" aria-label="Example pre-sign decision">
          <header className="case-file-head">
            <span>Example · nothing is signed or sent</span>
            <code>Ethereum · transfer</code>
          </header>
          <CaseStages stages={signStages} />
          <footer className="case-file-foot">
            <span>Decoded</span>
            <span>Simulated</span>
            <span>Compared with your words</span>
            <Link to="/check">Open the examples</Link>
          </footer>
        </div>
      </section>
      <section
        className="pitch presign-section"
        aria-labelledby="presign-title"
      >
        <div className="pitch-head">
          <span className="pitch-marker">Before you sign</span>
          <h2 id="presign-title">
            A second opinion
            <br />
            <span className="dim">for AI agents with wallets.</span>
          </h2>
          <p>
            An MCP server that reads a transaction or signature before an agent
            signs it: approvals, permits, transfers, swaps, NFT listings. It
            compares the payload with what the user asked for. Fixed rules
            decide; a model only reads the request, and its reading must quote
            the user&apos;s words.
          </p>
          <figure className="scoreboard">
            <dl>
              <div>
                <dt>Allow</dt>
                <dd>35</dd>
              </div>
              <div>
                <dt>Warn</dt>
                <dd>62</dd>
              </div>
              <div>
                <dt>Block</dt>
                <dd>3</dd>
              </div>
            </dl>
            <figcaption>
              Verdicts on 100 Ethereum approvals and batches, 24 Dec 2026. The
              mix on real traffic, not an accuracy score.
            </figcaption>
          </figure>
          <div className="presign-links">
            <a
              className="hero-text-link"
              href="https://github.com/eshitakundu/TraceIntel/blob/main/docs/presign.md"
              target="_blank"
              rel="noreferrer"
            >
              How it works
            </a>
          </div>
        </div>
        <ul className="risk-ledger">
          {presign.map((item, index) => (
            <li key={item.signal}>
              <span className="ledger-index" aria-hidden="true">
                0{index + 1}
              </span>
              <div>
                <span className="ledger-signal">{item.signal}</span>
                <h3>{item.title}</h3>
              </div>
              <p>{item.text}</p>
            </li>
          ))}
        </ul>
      </section>
      <section
        className="home-hero approvals-section"
        id="approvals"
        aria-labelledby="approvals-title"
      >
        <h2 id="approvals-title">What changed after you approved it?</h2>
        <div className="hero-brief">
          <p>
            The same tool looks back. Paste a transaction you already signed to
            see what its approvals still allow today, and whether to revoke
            them.
          </p>
          <div className="hero-actions">
            <a className="hero-text-link" href="#walkthrough">
              Watch the 1:56 walkthrough
            </a>
            <a className="hero-text-link" href="#analyze">
              Run a transaction
            </a>
          </div>
        </div>
        <div className="case-file" aria-label="Example TraceIntel decision">
          <header className="case-file-head">
            <span>Real example · recorded 16 Dec 2026</span>
            <code>Ethereum · 0x9f97…ca3d</code>
          </header>
          <CaseStages stages={approvalStages} />
          <footer className="case-file-foot">
            <span>Historical RPC</span>
            <span>Live state</span>
            <span>Cited decision</span>
            <Link to="/reports/saved-live">Open this report</Link>
          </footer>
        </div>
      </section>
      <DemoWalkthrough />
      <div id="analyze" className="analyze-anchor">
        <div className="analyze-intro">
          <span>Use the live system</span>
          <h2>Trace your own transaction.</h2>
          <p>
            Public chain data only. No wallet connection, signing, or private
            information required.
          </p>
        </div>
        <div>
          <TransactionForm ready={state === "connected"} />
        </div>
      </div>
      <section className="pitch risk-section" aria-labelledby="why-title">
        <div className="pitch-head">
          <span className="pitch-marker">Exposure, after the transaction</span>
          <h2 id="why-title">
            A finished transaction
            <br />
            <span className="dim">can leave access open.</span>
          </h2>
        </div>
        <ul className="risk-ledger">
          {why.map((item, index) => (
            <li key={item.title}>
              <span className="ledger-index" aria-hidden="true">
                0{index + 1}
              </span>
              <div>
                <span className="ledger-signal">{item.signal}</span>
                <h3>{item.title}</h3>
              </div>
              <p>{item.text}</p>
            </li>
          ))}
        </ul>
      </section>
      <section className="pitch process-section" aria-labelledby="how-title">
        <div className="pitch-head">
          <span className="pitch-marker">One transaction, examined twice</span>
          <h2 id="how-title">Four steps. One answer.</h2>
        </div>
        <ol className="process-trace">
          {how.map((step) => (
            <li key={step.key}>
              <span className="trace-node" aria-hidden="true">
                {step.key}
              </span>
              <div>
                <h3>{step.title}</h3>
                <p>{step.text}</p>
              </div>
            </li>
          ))}
        </ol>
      </section>
      <section
        className="pitch principles-section"
        aria-labelledby="different-title"
      >
        <div className="pitch-head">
          <span className="pitch-marker">Built to show its work</span>
          <h2 id="different-title">
            Evidence first.
            <br />
            <span className="dim">AI where it helps.</span>
          </h2>
        </div>
        <div className="principle-ledger">
          {different.map((item) => (
            <article key={item.title}>
              <span>{item.rule}</span>
              <div>
                <h3>{item.title}</h3>
                <p>{item.text}</p>
              </div>
            </article>
          ))}
        </div>
      </section>
    </>
  );
}
