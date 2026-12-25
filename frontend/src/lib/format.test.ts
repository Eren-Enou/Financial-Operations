import { describe, expect, it } from "vitest";
import { compareAmounts, formatDate, formatChange, formatMoney, isZero, label, shareOf } from "./format";

describe("money", () => {
  it("keeps every digit", () => {
    expect(formatMoney("1234567.89", "USD")).toBe("$1,234,567.89");
    expect(formatMoney("0.05", "USD")).toBe("$0.05");
    expect(formatMoney("-1234.50", "CAD")).toBe("-CA$1,234.50");
    expect(formatMoney("1500", "JPY")).toBe("¥1,500");
    expect(formatMoney("1.234", "KWD")).toBe("KD 1.234");
    // As a JavaScript number this would read 90,071,992,547,409.92.
    expect(formatMoney("90071992547409.93", "USD")).toBe("$90,071,992,547,409.93");
  });

  it("refuses what isn't an exact amount", () => {
    expect(() => formatMoney("1e5", "USD")).toThrow();
    expect(() => formatMoney("", "USD")).toThrow();
  });

  it("compares by value and not by spelling", () => {
    expect(["100.00", "9.50", "-3.00", "20"].sort(compareAmounts)).toEqual([
      "-3.00",
      "9.50",
      "20",
      "100.00",
    ]);
    expect(compareAmounts("90071992547409.93", "90071992547409.92")).toBe(1);
    expect(isZero("0.00")).toBe(true);
    expect(isZero("-0.01")).toBe(false);
  });

  it("shares a whole without dividing by zero", () => {
    expect(shareOf("25.00", "100.00")).toBe(25);
    expect(shareOf("1.00", "0.00")).toBe(0);
  });
});

it("shows a calendar date as that day in every time zone", () => {
  expect(formatDate("2026-01-01")).toBe("Jan 1, 2026");
  expect(formatDate(null)).toBe("—");
});

it("labels API values", () => {
  expect(label("partially_paid")).toBe("Partially paid");
  expect(label("days_over_90")).toBe("Over 90 days");
});

it("a change shows its direction, and no change has none", () => {
  expect(formatChange("1234.50", "USD")).toBe("+$1,234.50");
  expect(formatChange("-0.01", "USD")).toBe("-$0.01");
  expect(formatChange("0.00", "USD")).toBe("$0.00");
});
