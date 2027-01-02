import { useState } from "react";
import approvals from "../data/approvals.json";

// Verdicts on 100 Ethereum approvals and batches, 24 Dec 2026
// (evals/results/presign-live-fresh.json).
const verdicts = [
  {
    key: "allow",
    word: "allowed",
    text: "Published protocol contracts, and people taking old permissions back.",
  },
  {
    key: "warn",
    word: "warned",
    text: "An unknown spender, a rate it can't check, or a read that failed. It asks you first.",
  },
  {
    key: "block",
    word: "blocked",
    text: "Two handed their tokens to a private key. One trusted a contract that a single key can swap out.",
  },
];

/** Every transaction behind the numbers, each a link to the real thing. */
export default function Register() {
  const [shown, setShown] = useState("block");
  return (
    <div className="register" data-shown={shown}>
      <div className="register-keys" role="group" aria-label="Show in the list">
        {verdicts.map(({ key, word, text }) => (
          <button
            type="button"
            className={key}
            aria-pressed={shown === key}
            onClick={() => setShown(key)}
            key={key}
          >
            <strong>
              {approvals.filter(([, verdict]) => verdict === key).length} {word}
            </strong>
            <span>{text}</span>
          </button>
        ))}
      </div>
      <ol>
        {approvals.map(([hash, verdict]) => (
          <li className={verdict} key={hash}>
            <a
              href={"https://etherscan.io/tx/" + hash}
              target="_blank"
              rel="noreferrer"
            >
              {hash.slice(0, 6)}
              <span className="rest">…{hash.slice(-4)}</span>{" "}
              <span className="said">{verdict}</span>
            </a>
          </li>
        ))}
      </ol>
    </div>
  );
}
