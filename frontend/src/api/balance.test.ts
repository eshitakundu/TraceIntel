import { describe as group, expect, it } from "vitest";
import type { BalanceChange } from "../types/presign";
import { describe, units } from "./balance";

const change: BalanceChange = {
  kind: "token",
  asset: "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
  symbol: "USDC",
  decimals: 6,
  direction: "out",
  amount_raw: "1500000000",
  token_id: null,
  emptied: false,
  recipients: [],
};

group("balance changes", () => {
  it("keeps large amounts exact", () => {
    expect(units("123456789012345678901234567890", 18)).toBe(
      "123,456,789,012.345678",
    );
    expect(units("1", 18)).toBe("<0.000001");
    expect(units("7", 0)).toBe("7");
    expect(units("1000", null)).toBe("1,000 raw units");
  });
  it("names the contract next to every symbol, and drops odd symbols", () => {
    expect(describe(change, "ETH")).toEqual({
      amount: "1,500 USDC",
      source: "0xa0b8…eb48",
    });
    expect(
      describe({ ...change, symbol: "visit evil.test" }, "ETH").amount,
    ).toBe("1,500 tokens");
  });
  it("describes native currency and NFTs", () => {
    expect(
      describe(
        { ...change, kind: "native", amount_raw: "10" + "0".repeat(15) },
        "ETH",
      ).amount,
    ).toBe("0.01 ETH");
    expect(
      describe(
        { ...change, kind: "nft", amount_raw: "1", token_id: "7" },
        "ETH",
      ).amount,
    ).toBe("NFT #7");
  });
});
