/** Corrections, reconciliation and changes, the way a user sees them. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";
import type {
  Changes,
  ImportBatch,
  InvoiceDetail,
  ItemChange,
  Proposal,
  Reconciliation,
} from "../api/types";
import { renderAt, stubApi } from "../test/render";
import { ChangesPage } from "./Changes";
import { ImportPage } from "./Imports";
import { ReconciliationPage, ReconciliationsPage } from "./Reconciliation";
import { InvoicePage } from "./Records";

beforeEach(() => localStorage.clear());

// --- Corrections ---

const batch: Partial<ImportBatch> = {
  id: 3,
  filename: "invoices.csv",
  record_type: "invoices",
  status: "previewed",
  date_format: "YYYY-MM-DD",
  created_by: "Test Person",
  created_at: "2026-12-24T10:00:00Z",
  total_rows: 3,
  accepted_rows: 1,
  rejected_rows: 0,
  conflict_rows: 2,
  corrected_rows: 0,
  already_imported_rows: 0,
  warning_rows: 0,
  is_duplicate: false,
  headers: ["invoice_number"],
  mapping: { invoice_number: "invoice_number" },
  notices: [],
};

function proposal(number: string, digest: string): Proposal {
  return {
    key: `invoice:${number}`,
    digest,
    record: { type: "invoice", id: 9, label: number },
    customer_name: "Acme",
    from_version: 1,
    changes: [{ label: "Amount", before: "USD 100.00", after: "USD 130.00" }],
    cautions: ["The file may be an older export."],
    row_numbers: [2],
    affects_from: "2026-10-01",
  } as Proposal;
}

const balance = { outstanding: "100.00", overdue: "0.00", unapplied: "0.00", over_applied: "0.00" };
const importAnswers = {
  "GET /import-templates": [],
  "GET /imports/3/rows": { total: 0, rows: [] },
  "GET /imports/3": batch,
  "GET /imports/3/corrections": [proposal("I1", "aaa"), proposal("I2", "bbb")],
  "POST /imports/3/corrections/preview": {
    as_of: "2026-12-24",
    references_matched: 0,
    effects: [
      {
        customer_id: 1,
        customer_name: "Acme",
        currency: "USD",
        before: { ...balance, net: "100.00" },
        after: { ...balance, outstanding: "130.00", net: "130.00" },
      },
    ],
  },
  "POST /imports/3/commit": { ...batch, status: "committed" },
};

test("a correction needs a selection, a look at its effect and a reason", async () => {
  const user = userEvent.setup();
  const seen = stubApi(importAnswers);
  renderAt("/imports/3", "/imports/:id", <ImportPage />);
  const first = await screen.findByLabelText<HTMLInputElement>("Accept the change to invoice I1");
  expect(first.checked).toBe(false); // Nothing is accepted by default.
  expect(screen.getAllByText("The file may be an older export.")).toHaveLength(2);
  expect(screen.queryByRole("button", { name: /Accept 1/ })).toBeNull();

  await user.click(first);
  await user.click(screen.getByRole("button", { name: "Show the effect of 1 correction" }));
  await screen.findByText("$130.00", { selector: "td:nth-child(2) *" });
  const accept = screen.getByRole<HTMLButtonElement>("button", {
    name: "Accept 1 correction and import 1 new row",
  });
  expect(accept.disabled).toBe(true);
  await user.type(screen.getByLabelText(/Why is this correct/), "Agreed with the customer.");
  await user.click(accept);
  await waitFor(() =>
    expect(seen.find((s) => s.url === "/api/imports/3/commit")?.body).toEqual({
      corrections: [{ key: "invoice:I1", digest: "aaa" }],
      reason: "Agreed with the customer.",
    }),
  );
});

test("another selection hides an effect that was calculated for the first one", async () => {
  const user = userEvent.setup();
  stubApi(importAnswers);
  renderAt("/imports/3", "/imports/:id", <ImportPage />);
  await user.click(await screen.findByLabelText("Accept the change to invoice I1"));
  await user.click(screen.getByRole("button", { name: /Show the effect/ }));
  await screen.findByRole("button", { name: /Accept 1 correction/ });
  await user.click(screen.getByLabelText("Accept the change to invoice I2"));
  expect(screen.queryByRole("button", { name: /Accept . correction/ })).toBeNull();
  expect(screen.getByRole("button", { name: "Show the effect of 2 corrections" })).toBeTruthy();
});

test("importing the new rows alone accepts no correction", async () => {
  const user = userEvent.setup();
  const seen = stubApi(importAnswers);
  renderAt("/imports/3", "/imports/:id", <ImportPage />);
  await screen.findByText(/unless you accept them as corrections/);
  await user.click(screen.getByRole("button", { name: "Import 1 row" }));
  await waitFor(() =>
    expect(seen.find((s) => s.url === "/api/imports/3/commit")).toMatchObject({ body: null }),
  );
});

test("a voided invoice says so, instead of showing a balance of zero", async () => {
  const invoice: Partial<InvoiceDetail> = {
    as_of: "2026-12-24",
    position: null,
    number: "I1",
    customer_id: 1,
    customer_name: "Acme",
    issued_on: "2026-10-01",
    reversed_on: "2026-12-01",
    source_record_id: 5,
    version: 2,
    lines: [],
    exception_ids: [],
  };
  const change = { label: "Void date", before: null, after: "2026-12-01" };
  stubApi({
    "GET /invoices/9": invoice,
    "GET /exceptions": { last_run: null, rows: [] },
    "GET /tasks": [],
    "GET /records/invoice/9/corrections": [
      {
        id: 1,
        from_version: 1,
        to_version: 2,
        changes: [change],
        reason: "Entered twice.",
        accepted_by: "Ada",
        accepted_at: "2026-12-02T10:00:00Z",
        import_id: 3,
        previous_source_record_id: 4,
      },
    ],
  });
  renderAt("/invoices/9", "/invoices/:id", <InvoicePage />);
  expect(await screen.findByText(/voided as of Dec 1, 2026/)).toBeTruthy();
  expect(await screen.findByText("Reason: Entered twice.")).toBeTruthy();
  expect(screen.queryByText("$0.00")).toBeNull();
});

// --- Reconciliation ---

const result = {
  id: 8,
  created_at: "2026-12-24T10:00:00Z",
  created_by: "Ada",
  report_total: "600.00",
  calculated_total: "900.00",
  difference: "-300.00",
  matched: 0,
  to_review: 2,
  is_complete: true,
  records_changed_since: false,
  zero_not_listed: 0,
  groups: [
    { status: "different", customers: 1, report: "600.00", calculated: "700.00", difference: "-100.00" },
    { status: "not_in_report", customers: 1, report: null, calculated: "200.00", difference: "-200.00" },
  ],
  lines: [
    {
      id: 1,
      status: "different",
      customer_id: 1,
      customer_code: "C1",
      customer_name: "Acme",
      report: "600.00",
      calculated: "700.00",
      difference: "-100.00",
      report_row_id: 1,
      hint: "A payment of USD 100.00 isn't applied here.",
    },
    {
      id: 2,
      status: "not_in_report",
      customer_id: 2,
      customer_code: "C2",
      customer_name: "Bolt",
      report: null,
      calculated: "200.00",
      difference: null,
      report_row_id: null,
      hint: null,
    },
  ],
  report: {
    id: 4,
    filename: "aging.csv",
    file_sha256: "x",
    as_of: "2026-12-24",
    currency: "USD",
    basis: "open_invoices",
    aged_by: "due_date",
    stated_total: null,
    notices: [],
    total_rows: 1,
    rows_without_customer: 0,
    created_by: "Ada",
    created_at: "2026-12-24T10:00:00Z",
    comparisons: [],
  },
} as unknown as Reconciliation;

test("a missing figure is shown as missing, and a difference isn't called an error", async () => {
  stubApi({ "GET /reconciliation/comparisons/8": result });
  renderAt("/reconciliation/8", "/reconciliation/:id", <ReconciliationPage />);
  const row = (await screen.findByRole("link", { name: "Bolt" })).closest("tr");
  const cells = within(row as HTMLElement).getAllByRole("cell");
  expect(cells.map((c) => c.textContent)).toEqual([
    "BoltC2", "Not in the report", "—", "$200.00", "—", "—",
  ]);
  expect(screen.getByText("A difference isn't proof of an error")).toBeTruthy();
  expect(screen.getByText("A payment of USD 100.00 isn't applied here.")).toBeTruthy();
});

test("columns can be chosen when the report uses other names", async () => {
  const user = userEvent.setup();
  const error = {
    code: "column_not_mapped",
    message: "Choose the column for: Customer ID.",
    details: { headers: ["Acct", "balance"], mapping: { customer_id: null, total: "balance" } },
  };
  const answers: Record<string, unknown> = {
    "GET /reconciliation/reports": [],
    "GET /reconciliation/format": {
      columns: [
        { name: "customer_id", label: "Customer ID", required: true, description: "" },
        { name: "total", label: "Balance", required: true, description: "" },
      ],
    },
    "POST /reconciliation/reports": new Response(JSON.stringify({ error }), { status: 400 }),
  };
  const seen = stubApi(answers);
  renderAt("/reconciliation", "/reconciliation", <ReconciliationsPage />);
  const file = new File(["Acct,balance\nC1,5\n"], "aging.csv", { type: "text/csv" });
  const input = await screen.findByLabelText<HTMLInputElement>(/Aging report/);
  await user.upload(input, file);
  expect(input.required).toBe(true);
  input.required = false; // jsdom doesn't count a simulated upload as a value.
  await user.type(screen.getByLabelText(/Reporting date/), "2026-12-24");
  await user.type(screen.getByLabelText(/Currency/), "USD");

  // What the balances mean is never assumed.
  await user.click(screen.getByRole("button", { name: "Compare" }));
  expect(seen.some((s) => s.method === "POST")).toBe(false);
  await user.selectOptions(screen.getByLabelText(/What the balances mean/), "open_invoices");
  await user.click(screen.getByRole("button", { name: "Compare" }));

  await user.selectOptions(await screen.findByLabelText("Column for Customer ID (required)"), "Acct");
  answers["POST /reconciliation/reports"] = result;
  await user.click(screen.getByRole("button", { name: "Compare" }));
  await screen.findByText("Another page");
  const sent = seen.filter((s) => s.method === "POST").at(-1)?.body as FormData;
  expect(JSON.parse(String(sent.get("mapping")))).toEqual({ customer_id: "Acct", total: "balance" });
  expect(sent.get("basis")).toBe("open_invoices");
});

// --- Changes ---

function item(over: Partial<ItemChange>): ItemChange {
  return {
    kind: "new",
    cause: "records",
    exception_id: 1,
    rule_id: "AR-OVERDUE",
    rule_name: "Overdue invoices",
    title: "Invoice I1 is overdue",
    customer_id: 1,
    customer_name: "Acme",
    currency: "USD",
    amount_before: null,
    amount_after: "100.00",
    amount_change: null,
    severity_before: null,
    severity_after: "low",
    severity_raised: false,
    severity_lowered: false,
    status: "open",
    outcome: null,
    was_reopened: false,
    recurrences: 0,
    records: [],
    ...over,
  };
}

const check = {
  id: 1,
  as_of: "2026-11-24",
  is_live: true,
  created_at: "2026-11-24T10:00:00Z",
  checked_by: "Ada",
  import_id: null,
  import_filename: null,
  can_compare: true,
};
const latest = { ...check, id: 2, as_of: "2026-12-24", created_at: "2026-12-24T10:00:00Z" };
const changes: Changes = {
  checkpoint: {
    id: 1,
    run_id: 1,
    as_of: "2026-11-24",
    reviewed_by: "Ada",
    note: null,
    created_at: "2026-11-24T11:00:00Z",
  },
  latest,
  comparison: {
    start: check,
    end: latest,
    date_changed: true,
    records_changed: true,
    separable: true,
    items: [
      item({ title: "Invoice I1 is overdue", cause: "date" }),
      item({ title: "Invoice I2 is overdue", exception_id: 2 }),
      item({
        kind: "no_longer_detected",
        title: "Invoice I3 is overdue",
        exception_id: 3,
        amount_before: "50.00",
        amount_after: null,
        severity_before: "low",
        severity_after: null,
      }),
      item({
        kind: "continuing",
        title: "Invoice I4 is overdue",
        exception_id: 4,
        cause: "both",
        amount_before: "80.00",
        amount_after: "60.00",
        amount_change: "-20.00",
        severity_before: "low",
        severity_after: "medium",
        severity_raised: true,
      }),
    ],
    totals: [
      {
        currency: "USD",
        name: "overdue",
        before: "130.00",
        after: "260.00",
        change: "130.00",
        due_to_records: "30.00",
        due_to_date: "100.00",
      },
    ],
    imports: [],
    corrections: [],
    decisions: [],
  },
};

test("changes are sorted by kind, with their cause, and gone isn't called resolved", async () => {
  stubApi({ "GET /changes": changes, "GET /checks": [latest, check] });
  renderAt("/changes", "/changes", <ChangesPage />);
  const panel = async (name: string) => within(await screen.findByRole("region", { name }));
  await screen.findByText(/Each change says which of the two caused it/);

  const fresh = await panel("New");
  expect(fresh.getByRole("link", { name: "Invoice I1 is overdue" })).toBeTruthy();
  expect(fresh.getByText("Time passed")).toBeTruthy();
  expect(fresh.getByText("New or corrected records")).toBeTruthy();

  const gone = (await screen.findByRole("link", { name: "Invoice I3 is overdue" })).closest("tr");
  expect(gone?.textContent).toContain("Open");
  expect(gone?.textContent).not.toContain("Resolved");
  expect(screen.getByText(/each one keeps its status until someone resolves it/)).toBeTruthy();

  const row = screen.getByRole("link", { name: "Invoice I4 is overdue" }).closest("tr");
  expect(row?.textContent).toContain("Raised from low");
  expect(row?.textContent).toContain("-$20.00");
  expect(screen.getByText("+$100.00")).toBeTruthy();
});

test("a review covers the check that was on screen", async () => {
  const user = userEvent.setup();
  const seen = stubApi({
    "GET /changes": changes,
    "GET /checks": [latest, check],
    "POST /review-checkpoints": {},
  });
  renderAt("/changes", "/changes", <ChangesPage />);
  await user.click(await screen.findByRole("button", { name: "Mark as reviewed" }));
  await waitFor(() =>
    expect(seen.find((s) => s.method === "POST")?.body).toEqual({ run_id: 2, note: null }),
  );
});

test("without a review, the page says how to get a starting point", async () => {
  stubApi({
    "GET /changes": { checkpoint: null, latest, comparison: null },
    "GET /checks": [latest],
  });
  renderAt("/changes", "/changes", <ChangesPage />);
  expect(await screen.findByText(/mark them as reviewed/)).toBeTruthy();
  expect(screen.queryByText(/No longer detected/)).toBeNull();
});
