import { useState } from "react";
import { Link, NavLink, useParams, useSearchParams } from "react-router-dom";
import { toQuery } from "../api/client";
import type { CustomerBalances, Invoices, Settlements, Summary, Totals } from "../api/types";
import { type Column, DataTable, type Sort } from "../components/DataTable";
import { Options } from "../components/forms";
import { invoiceColumns, settlementColumns } from "../components/tables";
import { Empty, Field, Loaded, Money, Page, Panel } from "../components/ui";
import { formatDate, label, plural } from "../lib/format";
import { useApi, useWorkspace } from "../lib/workspace";

const PAGE_SIZE = 100;

export function ReceivablesPage() {
  const { tab } = useParams();
  const { asOf } = useWorkspace();
  const summary = useApi<Summary>("/receivables/summary", { as_of: asOf });
  return (
    <Page title="Receivables" subtitle={`Balances as of ${formatDate(asOf)}`}>
      <Loaded query={summary}>
        {(data) =>
          data.currencies.length === 0 ? (
            <Panel title="No balances">
              <p>
                No records exist up to this reporting date. Choose a later one, or{" "}
                <Link to="/imports">import records</Link>.
              </p>
            </Panel>
          ) : (
            <TieOut currencies={data.currencies} />
          )
        }
      </Loaded>
      <nav className="tabs" aria-label="Receivables">
        <NavLink to="/receivables/customers">Customers</NavLink>
        <NavLink to="/receivables/invoices">Invoices</NavLink>
        <NavLink to="/receivables/payments">Payments and credits</NavLink>
      </nav>
      {tab === "customers" && <Customers />}
      {tab === "invoices" && <InvoiceList />}
      {tab === "payments" && <SettlementList />}
      {!["customers", "invoices", "payments"].includes(tab ?? "") && (
        <Empty>Choose one of the lists above.</Empty>
      )}
    </Page>
  );
}

/** Shows how the source documents lead to the net receivable, one line per currency. */
function TieOut(props: { currencies: Totals[] }) {
  const money = (key: string, header: string, get: (t: Totals) => string, to?: string) => ({
    key,
    header,
    money: true,
    render: (t: Totals) => {
      const amount = <Money amount={get(t)} currency={t.currency} dim />;
      return to ? <Link to={`${to}${to.includes("?") ? "&" : "?"}currency=${t.currency}`}>{amount}</Link> : amount;
    },
  });
  const mismatch = props.currencies.some((t) => !/^0(\.0+)?$/.test(t.difference));
  return (
    <Panel title="How the balance adds up" flush>
      {mismatch && (
        <p className="notice notice-error" role="alert">
          The open balances don't match the source documents. Don't rely on these figures.
        </p>
      )}
      <DataTable
        caption="From source documents to the net receivable, by currency"
        rows={props.currencies}
        rowKey={(t) => t.currency}
        empty=""
        columns={[
          { key: "currency", header: "Currency", render: (t) => t.currency },
          money("invoiced", "Invoiced", (t) => t.invoiced, "/receivables/invoices?view=all"),
          money("payments", "− Payments", (t) => t.payments, "/receivables/payments?kind=payment"),
          money("credits", "− Credits", (t) => t.credits, "/receivables/payments?kind=credit"),
          money("net", "= Net receivable", (t) => t.net),
          money("outstanding", "Outstanding", (t) => t.outstanding, "/receivables/invoices"),
          money("overdue", "Of which overdue", (t) => t.overdue, "/receivables/invoices?view=overdue"),
          money("unapplied_payments", "Unapplied payments", (t) => t.unapplied_payments, "/receivables/payments?kind=payment&unapplied_only=true"),
          money("unapplied_credits", "Unapplied credits", (t) => t.unapplied_credits, "/receivables/payments?kind=credit&unapplied_only=true"),
          money("over_applied", "Over-applied", (t) => t.over_applied, "/receivables/invoices?view=over_applied"),
        ]}
      />
    </Panel>
  );
}

/** Keeps a list's filters in the address, so that a filtered list can be linked to. */
function useFilters() {
  const [params, setParams] = useSearchParams();
  const get = (name: string) => params.get(name) ?? "";
  const set = (name: string, value: string) =>
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        if (value) next.set(name, value);
        else next.delete(name);
        return next;
      },
      { replace: true },
    );
  return { get, set };
}

type Filters = ReturnType<typeof useFilters>;

function SearchField(props: { filters: Filters; hint: string }) {
  return (
    <Field label="Search">
      <input
        type="search"
        placeholder={props.hint}
        value={props.filters.get("q")}
        onChange={(e) => props.filters.set("q", e.target.value)}
      />
    </Field>
  );
}

function CurrencyField(props: { filters: Filters }) {
  const { asOf } = useWorkspace();
  const summary = useApi<Summary>("/receivables/summary", { as_of: asOf });
  return (
    <Field label="Currency">
      <select
        value={props.filters.get("currency")}
        onChange={(e) => props.filters.set("currency", e.target.value)}
      >
        <option value="">All, listed separately</option>
        {summary.data?.currencies.map((c) => <option key={c.currency}>{c.currency}</option>)}
      </select>
    </Field>
  );
}

type BalanceRow = CustomerBalances["rows"][number];

function Customers() {
  const { asOf } = useWorkspace();
  const filters = useFilters();
  const query = useApi<CustomerBalances>("/receivables/customers", {
    as_of: asOf,
    q: filters.get("q"),
    currency: filters.get("currency"),
    overdue_only: filters.get("overdue_only"),
  });
  const money = (key: string, header: string, get: (t: Totals) => string): Column<BalanceRow> => ({
    key,
    header,
    money: true,
    render: (r) => (
      <Money amount={r.totals && get(r.totals)} currency={r.totals?.currency ?? null} dim />
    ),
    sort: (r) => (r.totals ? get(r.totals) : null),
  });
  const bucket = (index: number) => (t: Totals) => t.buckets[index]?.amount ?? "0";
  const columns: Column<BalanceRow>[] = [
    {
      key: "name",
      header: "Customer",
      render: (r) => (
        <>
          <Link to={`/customers/${r.customer_id}`}>{r.name}</Link>
          <span className="cell-note">
            {r.code}
            {!r.totals && ", no records yet"}
          </span>
        </>
      ),
      sort: (r) => r.name,
    },
    money("outstanding", "Outstanding", (t) => t.outstanding),
    money("overdue", "Overdue", (t) => t.overdue),
    money("current", "Current", bucket(0)),
    money("b1", "1–30", bucket(1)),
    money("b2", "31–60", bucket(2)),
    money("b3", "61–90", bucket(3)),
    money("b4", "Over 90", bucket(4)),
    money("b5", "No due date", bucket(5)),
    money("unapplied", "Unapplied payments", (t) => t.unapplied_payments),
    money("net", "Net", (t) => t.net),
  ];
  return (
    <Panel
      title="Customer balances"
      flush
      aside={query.data && plural(query.data.rows.length, "balance")}
    >
      <div className="panel-body filters">
        <SearchField filters={filters} hint="Name, ID or email" />
        <CurrencyField filters={filters} />
        <label className="check">
          <input
            type="checkbox"
            checked={filters.get("overdue_only") === "true"}
            onChange={(e) => filters.set("overdue_only", e.target.checked ? "true" : "")}
          />
          Overdue only
        </label>
      </div>
      <Loaded query={query}>
        {(data) => (
          <DataTable
            caption="Customer balances with aging"
            columns={columns}
            rows={data.rows}
            rowKey={(r) => `${r.customer_id}-${r.totals?.currency}`}
            initialSort={{ key: "outstanding", descending: true }}
            empty="No customers match."
          />
        )}
      </Loaded>
    </Panel>
  );
}

function Pager(props: { total: number; offset: number; onChange: (offset: number) => void }) {
  const { total, offset, onChange } = props;
  if (total <= PAGE_SIZE) return null;
  return (
    <div className="panel-body actions">
      <button type="button" disabled={offset === 0} onClick={() => onChange(offset - PAGE_SIZE)}>
        Previous
      </button>
      <span className="muted">
        {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
      </span>
      <button
        type="button"
        disabled={offset + PAGE_SIZE >= total}
        onClick={() => onChange(offset + PAGE_SIZE)}
      >
        Next
      </button>
    </div>
  );
}

/** Totals of every matching record, on this page or not. They tie out to the figure above. */
function sumFooter(sums: Invoices["sums"], get: (s: Invoices["sums"][number]) => string) {
  return sums.map((s) => (
    <div key={s.currency}>
      <Money amount={get(s)} currency={s.currency} />
    </div>
  ));
}

function withFooters<Row>(columns: Column<Row>[], footers: Record<string, Column<Row>["footer"]>) {
  return columns.map((c) => (c.key in footers ? { ...c, footer: footers[c.key] } : c));
}

const BUCKETS = ["current", "days_1_30", "days_31_60", "days_61_90", "days_over_90", "no_due_date"];

function usePaging(resetOn: string) {
  const [page, setPage] = useState({ resetOn, offset: 0 });
  // Changed filters start again from the first page.
  const offset = page.resetOn === resetOn ? page.offset : 0;
  return { offset, setOffset: (next: number) => setPage({ resetOn, offset: next }) };
}

function InvoiceList() {
  const { asOf } = useWorkspace();
  const filters = useFilters();
  const [sort, setSort] = useState<Sort>({ key: "due_on", descending: false });
  const params = {
    as_of: asOf,
    q: filters.get("q"),
    currency: filters.get("currency"),
    bucket: filters.get("bucket"),
    customer_id: filters.get("customer_id"),
    view: filters.get("view") || "open",
    sort: sort.key,
    descending: sort.descending,
  };
  const { offset, setOffset } = usePaging(toQuery(params));
  const query = useApi<Invoices>("/receivables/invoices", { ...params, limit: PAGE_SIZE, offset });
  return (
    <Panel title="Invoices" flush aside={query.data && plural(query.data.total, "invoice")}>
      <div className="panel-body filters">
        <SearchField filters={filters} hint="Invoice or customer" />
        <Field label="Show">
          <select
            value={filters.get("view") || "open"}
            onChange={(e) => filters.set("view", e.target.value)}
          >
            <Options
              values={["open", "overdue", "paid", "over_applied", "all"]}
              names={{ paid: "Fully paid or credited", over_applied: "Over-applied" }}
            />
          </select>
        </Field>
        <Field label="Age">
          <select
            value={filters.get("bucket")}
            onChange={(e) => filters.set("bucket", e.target.value)}
          >
            <option value="">Any</option>
            {BUCKETS.map((b) => (
              <option key={b} value={b}>
                {label(b)}
              </option>
            ))}
          </select>
        </Field>
        <CurrencyField filters={filters} />
        {filters.get("customer_id") && (
          <button type="button" onClick={() => filters.set("customer_id", "")}>
            Show all customers
          </button>
        )}
      </div>
      <Loaded query={query}>
        {(data) => (
          <>
            <DataTable
              caption="Invoices"
              columns={withFooters(invoiceColumns(true), {
                number: "Total",
                amount: sumFooter(data.sums, (s) => s.amount),
                outstanding: sumFooter(data.sums, (s) => s.open_amount),
              })}
              rows={data.rows}
              rowKey={(r) => r.id}
              sort={sort}
              onSort={setSort}
              empty="No invoices match."
            />
            <Pager total={data.total} offset={offset} onChange={setOffset} />
          </>
        )}
      </Loaded>
    </Panel>
  );
}

function SettlementList() {
  const { asOf } = useWorkspace();
  const filters = useFilters();
  const [sort, setSort] = useState<Sort>({ key: "dated_on", descending: true });
  const params = {
    as_of: asOf,
    q: filters.get("q"),
    kind: filters.get("kind"),
    currency: filters.get("currency"),
    unapplied_only: filters.get("unapplied_only"),
    sort: sort.key,
  };
  const { offset, setOffset } = usePaging(toQuery({ ...params, d: sort.descending }));
  const query = useApi<Settlements>("/receivables/settlements", {
    ...params,
    descending: String(sort.descending),
    limit: PAGE_SIZE,
    offset,
  });
  return (
    <Panel
      title="Payments and credits"
      flush
      aside={query.data && plural(query.data.total, "record")}
    >
      <div className="panel-body filters">
        <SearchField filters={filters} hint="Record, reference or customer" />
        <Field label="Type">
          <select value={filters.get("kind")} onChange={(e) => filters.set("kind", e.target.value)}>
            <option value="">Payments and credits</option>
            <Options values={["payment", "credit"]} names={{ payment: "Payments", credit: "Credits" }} />
          </select>
        </Field>
        <CurrencyField filters={filters} />
        <label className="check">
          <input
            type="checkbox"
            checked={filters.get("unapplied_only") === "true"}
            onChange={(e) => filters.set("unapplied_only", e.target.checked ? "true" : "")}
          />
          Unapplied only
        </label>
      </div>
      <Loaded query={query}>
        {(data) => (
          <>
            <DataTable
              caption="Payments and credits"
              columns={withFooters(settlementColumns(true), {
                external_id: "Total",
                amount: sumFooter(data.sums, (s) => s.amount),
                unapplied: sumFooter(data.sums, (s) => s.open_amount),
              })}
              rows={data.rows}
              rowKey={(r) => `${r.kind}-${r.id}`}
              sort={sort}
              onSort={setSort}
              empty="No payments or credits match."
            />
            <Pager total={data.total} offset={offset} onChange={setOffset} />
          </>
        )}
      </Loaded>
    </Panel>
  );
}
