import type { PayloadKind, UnsignedTx, Verdict } from "../types/presign";

/** Payloads that show each kind of verdict on Ethereum mainnet. The signer and the
 * private-key spender are placeholder addresses; the contracts are real. The simulated
 * example stakes ETH from an exchange's public wallet, which holds a balance to measure. */
export interface PresignExample {
  key: string;
  label: string;
  expect: Verdict;
  kind: PayloadKind;
  tx?: UnsignedTx;
  message?: string;
  userRequest?: string;
}

export const presignExamples: PresignExample[] = [
  {
    key: "permit2",
    label: "Unlimited USDC approval to Permit2",
    expect: "allow",
    kind: "transaction",
    tx: {
      from: "0x1234567890abcdef1234567890abcdef12345678",
      to: "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
      data: "0x095ea7b3000000000000000000000000000000000022d473030f116ddee9f6b43ac78ba3ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
      value: "0",
    },
  },
  {
    key: "key",
    label: "Unlimited USDC approval to a private key",
    expect: "block",
    kind: "transaction",
    tx: {
      from: "0x1234567890abcdef1234567890abcdef12345678",
      to: "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
      data: "0x095ea7b300000000000000000000000000000000000000000000000000000000deadbeefffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
      value: "0",
    },
  },
  {
    key: "mismatch",
    label: "Pays someone other than you asked",
    expect: "block",
    kind: "transaction",
    tx: {
      from: "0x1234567890abcdef1234567890abcdef12345678",
      to: "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
      data: "0xa9059cbb00000000000000000000000000000000000000000000000000000000deadbeef0000000000000000000000000000000000000000000000000000000002faf080",
      value: "0",
    },
    userRequest: "send 50 USDC to 0x1111111111111111111111111111111111111111",
  },
  {
    key: "simulated",
    label: "Unknown function, shown by simulation",
    expect: "warn",
    kind: "transaction",
    tx: {
      from: "0x28c6c06298d514db089934071355e5743bf21d60",
      to: "0xae7ab96520de3a18e5e111b5eaab095312d7fe84",
      data: "0xa1903eab0000000000000000000000000000000000000000000000000000000000000000",
      value: "10000000000000000",
    },
  },
  {
    key: "blind",
    label: "Blind hash to sign",
    expect: "block",
    kind: "message",
    message:
      "0x6fd43e7cffc31bb581d7421c8698e29aa2bd8e7186a394b85299908b4eb9b175",
  },
  {
    key: "siwe",
    label: "Sign-in message",
    expect: "allow",
    kind: "message",
    message:
      "example.org wants you to sign in with your Ethereum account:\n0x1234567890abcdef1234567890abcdef12345678\n\nURI: https://example.org\nVersion: 1\nChain ID: 1\nNonce: 32891756\nIssued At: 2026-12-22T10:00:00Z",
  },
];
