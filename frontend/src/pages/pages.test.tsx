import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";
import type { ExceptionDetail, ImportBatch, Summary } from "../api/types";
import { renderAt, stubApi } from "../test/render";
import { ExceptionPage, ExceptionsPage } from "./Exceptions";
import { ImportPage } from "./Imports";
import { ReceivablesPage } from "./Receivables";

beforeEach(() => localStorage.clear());

const exception: Partial<ExceptionDetail> = {
  id: 5,
  title: "Possible duplicate invoice",
  rule_id: "AR-DUP-INV",
  rule_name: "Possible duplicate invoices",
  explanation: "Two invoices look the same.",
  severity: "high",
  status: "open",
  classification: "potential",
  amount: "100.00",
  currency: "USD",
  first_detected_on: "2026-12-01",
  last_detected_on: "2026-12-02",
  is_current: true,
  customer_id: null,
  outcome: null,
  records: [],
  events: [],
  tasks: [],
};

test("every request names the user and organization", async () => {
  const seen = stubApi({ "GET /exceptions/5": exception });
  renderAt("/exceptions/5", "/exceptions/:id", <ExceptionPage />);
  await screen.findByRole("heading", { name: "Possible duplicate invoice" });
  expect(seen[0]?.headers).toMatchObject({ "X-Dev-User-Id": "1", "X-Organization-Id": "7" });
});

test("a potential finding is worded as one, not as a proven error", async () => {
  stubApi({ "GET /exceptions/5": exception });
  renderAt("/exceptions/5", "/exceptions/:id", <ExceptionPage />);
  expect(await screen.findByText("Potential: needs a decision")).toBeTruthy();
  expect(screen.queryByText(/Confirmed/)).toBeNull();
});

test("an exception can't be resolved without an outcome and an explanation", async () => {
  const user = userEvent.setup();
  const seen = stubApi({ "GET /exceptions/5": exception, "POST /exceptions/5/status": exception });
  renderAt("/exceptions/5", "/exceptions/:id", <ExceptionPage />);
  await user.click(await screen.findByRole("button", { name: "Resolve exception" }));
  expect(seen.some((s) => s.method === "POST")).toBe(false);

  await user.selectOptions(screen.getByLabelText("Outcome"), "not_a_discrepancy");
  await user.type(screen.getByLabelText("Explanation"), "Two separate orders.");
  await user.click(screen.getByRole("button", { name: "Resolve exception" }));
  await waitFor(() =>
    expect(seen.find((s) => s.method === "POST")?.body).toEqual({
      status: "resolved",
      outcome: "not_a_discrepancy",
      note: "Two separate orders.",
    }),
  );
});

test("a failed request explains itself and offers another try", async () => {
  const user = userEvent.setup();
  const answers: Record<string, unknown> = {};
  stubApi(answers);
  renderAt("/exceptions/5", "/exceptions/:id", <ExceptionPage />);
  expect((await screen.findByRole("alert")).textContent).toContain("This record doesn't exist.");
  answers["GET /exceptions/5"] = exception;
  await user.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByRole("heading", { name: "Possible duplicate invoice" });
});

const batch: Partial<ImportBatch> = {
  id: 3,
  filename: "invoices.csv",
  record_type: "invoices",
  status: "previewed",
  date_format: "YYYY-MM-DD",
  created_by: "Test Person",
  created_at: "2026-12-24T10:00:00Z",
  total_rows: 3,
  accepted_rows: 2,
  rejected_rows: 1,
  conflict_rows: 0,
  already_imported_rows: 0,
  warning_rows: 0,
  is_duplicate: false,
  headers: ["invoice_number"],
  mapping: { invoice_number: "invoice_number" },
  notices: [],
};
const importAnswers = {
  "GET /import-templates": [],
  "GET /imports/3/rows": { total: 0, rows: [] },
};

test("a preview says how many rows go in and how many stay out, and only imports on confirmation", async () => {
  const user = userEvent.setup();
  const seen = stubApi({
    ...importAnswers,
    "GET /imports/3": batch,
    "POST /imports/3/commit": { ...batch, status: "committed" },
  });
  renderAt("/imports/3", "/imports/:id", <ImportPage />);
  await screen.findByText(/Confirming imports 2 rows and leaves 1 out/);
  expect(seen.every((s) => s.method === "GET")).toBe(true);
  await user.click(screen.getByRole("button", { name: "Import 2 rows" }));
  await waitFor(() => expect(seen.some((s) => s.url === "/api/imports/3/commit")).toBe(true));
});

test("a file that was imported before can't be imported again", async () => {
  stubApi({ ...importAnswers, "GET /imports/3": { ...batch, is_duplicate: true } });
  renderAt("/imports/3", "/imports/:id", <ImportPage />);
  const button = await screen.findByRole<HTMLButtonElement>("button", { name: "Import 2 rows" });
  expect(button.disabled).toBe(true);
});

test("a balance that doesn't tie out raises an alarm instead of looking normal", async () => {
  const totals = {
    currency: "USD",
    invoiced: "100.00",
    payments: "0.00",
    credits: "0.00",
    net: "100.00",
    outstanding: "90.00",
    overdue: "0.00",
    unapplied_payments: "0.00",
    unapplied_credits: "0.00",
    over_applied: "0.00",
    difference: "10.00",
    buckets: [],
  };
  const answers: Record<string, unknown> = {
    "GET /receivables/summary": { as_of: "2026-12-24", currencies: [totals] } as unknown as Summary,
    "GET /receivables/customers": { rows: [] },
  };
  stubApi(answers);
  const { unmount } = renderAt("/receivables/customers", "/receivables/:tab", <ReceivablesPage />);
  expect((await screen.findByRole("alert")).textContent).toContain("Don't rely on these figures");
  unmount();

  answers["GET /receivables/summary"] = { currencies: [{ ...totals, difference: "0.00" }] };
  renderAt("/receivables/customers", "/receivables/:tab", <ReceivablesPage />);
  await screen.findByText("How the balance adds up");
  await screen.findByText("Invoiced");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("exceptions found for another date than the balances are pointed out", async () => {
  const run = {
    id: 1,
    as_of: "2020-01-01",
    new_count: 0,
    continuing_count: 0,
    cleared_count: 0,
    created_at: "2020-01-01T10:00:00Z",
  };
  stubApi({ "GET /exceptions/rules": [], "GET /exceptions": { last_run: run, rows: [] } });
  renderAt("/exceptions", "/exceptions", <ExceptionsPage />);
  expect(await screen.findByText(/Exceptions are as of Jan 1, 2020, not the reporting date/)).toBeTruthy();
});
