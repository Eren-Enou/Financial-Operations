/**
 * Money arrives as exact decimal text and stays text. It is never turned into a JavaScript
 * number, because that is a float. Comparing uses BigInt.
 */

const SYMBOLS: Record<string, string> = {
  AUD: "A$",
  CAD: "CA$",
  CHF: "CHF ",
  EUR: "€",
  GBP: "£",
  JPY: "¥",
  KWD: "KD ",
  MXN: "MX$",
  NZD: "NZ$",
  USD: "$",
};

const DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/;

function parts(amount: string): { negative: boolean; whole: string; fraction: string } {
  const match = DECIMAL.exec(amount);
  if (!match) throw new Error(`Not a decimal amount: ${amount}`);
  return { negative: match[1] === "-", whole: match[2] ?? "0", fraction: match[3] ?? "" };
}

/** "-1234.5" in USD becomes "-$1,234.5": digits are never added, dropped or rounded. */
export function formatMoney(amount: string, currency: string): string {
  const { negative, whole, fraction } = parts(amount);
  const grouped = whole.replace(/\B(?=(\d{3})+$)/g, ",");
  const symbol = SYMBOLS[currency] ?? `${currency} `;
  return `${negative ? "-" : ""}${symbol}${grouped}${fraction ? `.${fraction}` : ""}`;
}

/** The same, with a plus sign, for a change. Zero has no sign. */
export function formatChange(amount: string, currency: string): string {
  const text = formatMoney(amount, currency);
  return text.startsWith("-") || isZero(amount) ? text : `+${text}`;
}

const SCALE = 6;

function scaled(amount: string): bigint {
  const { negative, whole, fraction } = parts(amount);
  const value = BigInt(whole + fraction.padEnd(SCALE, "0").slice(0, SCALE));
  return negative ? -value : value;
}

export function compareAmounts(a: string, b: string): number {
  const x = scaled(a);
  const y = scaled(b);
  return x < y ? -1 : x > y ? 1 : 0;
}

export const isZero = (amount: string): boolean => scaled(amount) === 0n;

/** Share of a whole in tenths of a percent, rounded down. For labels and bar widths only. */
export function shareOf(part: string, whole: string): number {
  const total = scaled(whole);
  return total === 0n ? 0 : Number((scaled(part) * 1000n) / total) / 10;
}

/** A calendar date such as "2026-12-24". Shown as is, with no time zone to shift the day. */
export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const [year, month, day] = iso.slice(0, 10).split("-").map(Number);
  return new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeZone: "UTC" }).format(
    Date.UTC(year ?? 0, (month ?? 1) - 1, day),
  );
}

/** A moment in time, in the reader's own time zone. */
export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso),
  );
}

export function today(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

const LABELS: Record<string, string> = {
  current: "Current",
  days_1_30: "1–30 days",
  days_31_60: "31–60 days",
  days_61_90: "61–90 days",
  days_over_90: "Over 90 days",
  no_due_date: "No due date",
  over_applied: "Over-applied",
  discrepancy_corrected: "Discrepancy, corrected at the source",
  discrepancy_accepted: "Discrepancy, accepted as is",
  not_a_discrepancy: "Not a discrepancy",
  invoice_not_found: "Invoice not imported",
  invoice_of_other_customer: "Another customer's invoice",
  ambiguous_invoice_number: "Several invoices have this number",
  currency_mismatch: "Invoice in another currency",
  corrected: "Corrected",
  matched: "Matches",
  different: "Differs",
  not_in_report: "Not in the report",
  no_records: "No open records here",
  unknown_customer: "Unknown customer",
  duplicate_in_report: "Several rows in the report",
  unreadable_in_report: "Figure can't be read",
  report_total: "Total row",
  open_invoices: "Open invoices only",
  net_of_unapplied: "Net of unapplied payments and credits",
  due_date: "Due date",
  invoice_date: "Invoice date",
  net: "Net receivable",
  over_allocated: "Applied beyond the payment",
};

/** Turns an API value such as "partially_paid" into "Partially paid". */
export function label(value: string): string {
  const known = LABELS[value];
  if (known) return known;
  const text = value.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;
}
