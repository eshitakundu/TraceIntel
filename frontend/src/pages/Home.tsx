import { useState } from "react";
import { Link, useOutletContext } from "react-router-dom";
import type { useHealth } from "../hooks/useHealth";
import TransactionForm from "../components/TransactionForm";
import DemoWalkthrough from "../components/DemoWalkthrough";
import Register from "../components/Register";
import SigningScene from "../components/SigningScene";

const setups = [
  {
    title: "Let the agent ask",
    text: "It gets a tool to call before signing. That is advice, and an agent can ignore advice.",
    command:
      "claude mcp add traceintel -- uv --directory /path/to/TraceIntel run python scripts/presign_mcp.py",
  },
  {
    title: "Or stand in front of the wallet",
    text: "A guard sits before your local signer. Unless you say otherwise, only an allow gets through.",
    command:
      "uv run python scripts/presign_guard.py --wallet-url http://127.0.0.1:8545",
  },
];

function Command({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="command">
      <code>{text}</code>
      <button
        type="button"
        onClick={() =>
          void navigator.clipboard.writeText(text).then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1600);
          })
        }
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

export default function Home() {
  const { state, retry } = useOutletContext<ReturnType<typeof useHealth>>();
  return (
    <div className="home-hero">
      <SigningScene />

      <section className="verdicts" aria-labelledby="verdicts-title">
        <h2 id="verdicts-title">What it said to 100 real approvals</h2>
        <Register />
        <p className="fine">
          Ethereum approvals and batches from 24 December 2026. They carry no
          labels, so this shows what it answers, not how many thieves it
          catches. Fixed rules decide. An AI model may read your request, but it
          never sees the transaction and can&apos;t soften a verdict.{" "}
          <a
            href="https://github.com/eshitakundu/TraceIntel/blob/main/docs/presign.md"
            target="_blank"
            rel="noreferrer"
          >
            How it decides
          </a>
        </p>
      </section>

      <section className="setup" aria-labelledby="setup-title">
        <h2 id="setup-title">Put it between your agent and your wallet</h2>
        <div className="setup-ways">
          {setups.map(({ title, text, command }) => (
            <div key={title}>
              <h3>{title}</h3>
              <p>{text}</p>
              <Command text={command} />
            </div>
          ))}
        </div>
      </section>

      <section
        className="approvals"
        id="approvals"
        aria-labelledby="approvals-title"
      >
        <h2 id="approvals-title">Already signed it? Look again.</h2>
        <p>
          In January 2024 a wallet gave Aave&apos;s pool unlimited access to its
          USDC. The pool runs different code today, and that access is still
          open. <Link to="/reports/saved-live">Read the report</Link>, or paste
          a transaction of your own.
        </p>
        <TransactionForm ready={state === "connected"} />
        <p className="fine">
          Public chain data only. No wallet connection, no signing.{" "}
          <span role="status" className="live-state">
            {state === "connected"
              ? "Live analysis ready"
              : state === "checking"
                ? "Checking live analysis…"
                : state === "waking"
                  ? "Live analysis waking…"
                  : "Recorded demo available"}
          </span>
          {state === "unavailable" && (
            <button type="button" className="retry" onClick={retry}>
              Retry
            </button>
          )}
        </p>
        <DemoWalkthrough />
      </section>
    </div>
  );
}
