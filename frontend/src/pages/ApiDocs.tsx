import { Link } from "react-router-dom";
import Command from "../components/Command";
import Plate from "../components/Plate";

const ask = `curl https://traceintel.eshita.dev/api/v1/presign \\
  -H "Content-Type: application/json" \\
  -d '{
    "chain": "ethereum",
    "kind": "transaction",
    "tx": {
      "from": "0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045",
      "to": "0x000000000000000000000000000000000000beef",
      "value": "10000000000000000",
      "data": "0x"
    },
    "user_request": "send 0.01 ETH to 0x1111111111111111111111111111111111111111"
  }'`;

const answer = `{
  "verdict": "block",
  "headline": "BLOCK: Your request names 0x1111…1111, but this payload sends assets to 0x0000…beef.",
  "reasons": [
    { "rule": "REQUEST_OTHER_RECIPIENT", "severity": "block", … },
    { "rule": "SENDS_ASSETS", "severity": "warn", … }
  ],
  …
}`;

// backend/tests/test_foundation.py checks that every route of the API is listed here.
const calls = [
  ["POST", "/api/v1/presign", "Allow, warn or block for an unsigned payload."],
  [
    "POST",
    "/api/v1/analyses",
    "Starts a report on a past transaction: send chain and transaction_hash.",
  ],
  [
    "GET",
    "/api/v1/analyses/{job_id}",
    "How far the report is. Once complete, it carries report_id.",
  ],
  ["GET", "/api/v1/reports/{report_id}", "The saved report. It never changes."],
  [
    "GET",
    "/api/v1/reports/{report_id}/download",
    "The same report as a JSON file.",
  ],
  ["GET", "/api/v1/chains", "The supported chains: ethereum and monad."],
  ["GET", "/api/v1/health", "The API process is running."],
  ["GET", "/api/v1/ready", "The database and job queue are ready too."],
];

const notes = [
  {
    title: "What you can check",
    body: [
      "kind is transaction (send tx), typed_data (send owner and the EIP-712 typed_data) or message (send message).",
      "user_request is optional: the exact words of the person who will sign, up to 500 characters. With it, a payment to someone else is blocked.",
    ],
  },
  {
    title: "Limits",
    body: [
      "60 checks and 20 new reports an hour for each visitor. A check can be up to 64 KB and answers within 25 seconds.",
      "After a quiet period the first call can take up to two minutes, or fail with 502 while the API wakes. Try again.",
    ],
  },
  {
    title: "Errors",
    body: [
      "422: the payload is missing something or is malformed. 404: no such job or report. 413: the body is too large. 429: a limit was reached. 503: the chain or the database could not be read in time.",
      "Treat any error as “not checked”, never as an allow.",
    ],
  },
  {
    title: "Amounts",
    body: [
      "Amounts are decimal strings in the token's smallest unit. Keep them as strings or big integers; JavaScript numbers lose digits.",
    ],
  },
];

export default function ApiDocs() {
  return (
    <article className="document trace-light-page reference-page">
      <Plate show="mouth">
        <h1>Ask, and it answers.</h1>
      </Plate>
      <p className="lead">
        The same check as on this site, from your own code. No key and no
        sign-up. It reads public chain data and never signs or sends anything.
      </p>
      <div className="calls">
        <section>
          <h2>You ask</h2>
          <Command text={ask} />
        </section>
        <section>
          <h2>It answers</h2>
          <div className="command block">
            <code>{answer}</code>
          </div>
          <p className="note">
            Shortened. To try your own without code, use the{" "}
            <Link to="/check">pre-sign check</Link>.
          </p>
        </section>
      </div>
      <div className="table-scroll call-list">
        <table>
          <thead>
            <tr>
              <th>Call</th>
              <th>What you get</th>
            </tr>
          </thead>
          <tbody>
            {calls.map(([method, path, gives]) => (
              <tr key={path}>
                <td>
                  <code>
                    {method} {path}
                  </code>
                </td>
                <td>{gives}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="note">
        Every field is in the <a href="/openapi.json">OpenAPI file</a> and the{" "}
        <a
          href="https://github.com/eshitakundu/TraceIntel/blob/main/docs/api.md"
          target="_blank"
          rel="noreferrer"
        >
          full reference
        </a>
        .
      </p>
      <div className="doc-grid">
        {notes.map((note) => (
          <section className="doc-card" key={note.title}>
            <h2>{note.title}</h2>
            {note.body.map((text) => (
              <p key={text}>{text}</p>
            ))}
          </section>
        ))}
      </div>
    </article>
  );
}
