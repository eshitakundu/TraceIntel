import type { BalanceChange } from "../types/presign";

const short = (address: string) =>
  address.slice(0, 6) + "…" + address.slice(-4);

/** A raw integer amount in the token's units, to six decimals. BigInt: amounts exceed 2^53. */
export function units(raw: string, decimals: number | null): string {
  if (decimals === null)
    return BigInt(raw).toLocaleString("en-US") + " raw units";
  const digits = raw.padStart(decimals + 1, "0");
  const whole = BigInt(digits.slice(0, digits.length - decimals));
  const fraction = decimals ? digits.slice(-decimals) : "";
  const shown = fraction.slice(0, 6).replace(/0+$/, "");
  if (!whole && !shown && /[1-9]/.test(fraction)) return "<0.000001";
  return whole.toLocaleString("en-US") + (shown ? "." + shown : "");
}

/** What moved, and which contract says so. Symbols are the token author's claim. */
export function describe(change: BalanceChange, native: string) {
  if (change.kind === "native")
    return { amount: `${units(change.amount_raw, 18)} ${native}`, source: "" };
  const source = change.asset ? short(change.asset) : "";
  if (change.kind === "nft")
    return {
      amount:
        (change.amount_raw === "1" ? "" : change.amount_raw + " × ") +
        `NFT #${(change.token_id ?? "").slice(0, 12)}`,
      source,
    };
  const plain =
    change.symbol && /^[A-Za-z0-9][\w.+-]{0,15}$/.test(change.symbol);
  return {
    amount:
      units(change.amount_raw, change.decimals) +
      " " +
      (plain ? change.symbol : "tokens"),
    source,
  };
}
