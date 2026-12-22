import { describe } from "../api/balance";
import type { Simulation } from "../types/presign";

/** What running the unsigned transaction on the checked block did to the signer's wallet. */
export default function SimulationPanel({
  simulation,
  chain,
}: {
  simulation: Simulation;
  chain: string;
}) {
  const native = chain === "monad" ? "MON" : "ETH";
  return (
    <section className="presign-block" aria-labelledby="simulation-title">
      <h3 id="simulation-title">If you sign it now</h3>
      {simulation.status === "unavailable" && (
        <p className="simulation-note">
          This network&rsquo;s provider could not simulate it, so only what the
          payload says is checked.
        </p>
      )}
      {simulation.status === "unstable" && (
        <p className="simulation-note">
          It ran, but what it does could not be measured reliably: it behaved
          differently a second time, or its results made no sense.
        </p>
      )}
      {simulation.status === "fails" && (
        <p className="simulation-note">
          {simulation.insufficient_funds
            ? "It fails: the signer does not hold the amount it sends."
            : "It fails, so nothing would move."}
          {simulation.revert_reason && (
            <>
              {" "}
              The contract says: <q>{simulation.revert_reason}</q>
            </>
          )}
        </p>
      )}
      {simulation.status === "ok" && simulation.changes.length === 0 && (
        <p className="simulation-note">None of your balances change.</p>
      )}
      {simulation.changes.length > 0 && (
        <ul className="balance-list">
          {simulation.changes.map((change, index) => {
            const { amount, source } = describe(change, native);
            const out = change.direction === "out";
            return (
              <li key={index} className={change.direction}>
                <span className="balance-direction">
                  {out ? "You send" : "You receive"}
                </span>
                <span className="balance-amount">
                  {out ? "−" : "+"}
                  {amount}
                </span>
                <span className="balance-source">
                  {source && <code title={change.asset ?? ""}>{source}</code>}
                  {change.emptied && <span>all or nearly all of it</span>}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
