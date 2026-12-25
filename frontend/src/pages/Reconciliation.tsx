/** An accounting system's aging report, compared with the balances calculated here. */
import { type FormEvent, type ReactNode, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError } from "../api/client";
import type {
  Reconciliation,
  ReconciliationLine,
  ReconciliationLineDetail,
  ReconciliationSummary,
  Report,
  ReportFormat,
  ReportRow,
} from "../api/types";
import { RawRow } from "../components/corrections";
import { DataTable } from "../components/DataTable";
import { Options } from "../components/forms";
import {
  Badge,
  Change,
  ErrorText,
  Facts,
  Field,
  Loaded,
  Money,
  Page,
  Panel,
  RecordLink,
} from "../components/ui";
import { formatDate, formatDateTime, isZero, label, plural } from "../lib/format";
import { useApi, useSend } from "../lib/workspace";
import { DATE_FORMATS, DATE_NAMES } from "./Imports";

const TONE: Record<string, string> = { error: "notice-error", warning: "notice-warning", info: "" };

export function ReconciliationsPage() {
  const query = useApi<Report[]>("/reconciliation/reports");
  return (
    <Page
      title="Reconciliation"
      subtitle="Compare your accounting system's customer balances with the balances calculated here. Nothing is changed in either."
    >
      <div className="columns columns-main">
        <Panel title="Compared reports" flush>
          <Loaded query={query}>{(reports) => <ReportTable reports={reports} />}</Loaded>
        </Panel>
        <Upload reports={query.data ?? []} />
      </div>
    </Page>
  );
}

function ReportTable(props: { reports: Report[] }) {
  const rows = props.reports.flatMap((report) => {
    const newest = report.comparisons[0];
    return newest ? [{ report, newest }] : [];
  });
  return (
    <DataTable
      caption="Compared reports"
      rows={rows}
      rowKey={(r) => r.report.id}
      empty="No report has been compared yet. Export a customer aging summary from your accounting system and upload it here."
      columns={[
        {
          key: "file",
          header: "Report",
          render: ({ report, newest }) => (
            <>
              <Link to={`/reconciliation/${newest.id}`}>{report.filename}</Link>
              <span className="cell-note">{label(report.basis)}</span>
            </>
          ),
          sort: ({ report }) => report.filename,
        },
        {
          key: "as_of",
          header: "Reporting date",
          render: ({ report }) => <span className="nowrap">{formatDate(report.as_of)}</span>,
          sort: ({ report }) => report.as_of,
        },
        {
          key: "matched",
          header: "Match",
          numeric: true,
          render: ({ newest }) => newest.matched,
          sort: ({ newest }) => newest.matched,
        },
        {
          key: "review",
          header: "To review",
          numeric: true,
          render: ({ newest }) => newest.to_review,
          sort: ({ newest }) => newest.to_review,
        },
        {
          key: "difference",
          header: "Difference",
          money: true,
          render: ({ report, newest }) => (
            <>
              <Change amount={newest.difference} currency={report.currency} />
              {!newest.is_complete && <span className="cell-note">Incomplete</span>}
            </>
          ),
          sort: ({ newest }) => newest.difference,
        },
        {
          key: "when",
          header: "Compared",
          render: ({ newest }) => (
            <>
              <span className="nowrap">{formatDateTime(newest.created_at)}</span>
              <span className="cell-note">
                {newest.records_changed_since ? "Records changed since" : newest.created_by}
              </span>
            </>
          ),
          sort: ({ newest }) => newest.id,
        },
      ]}
    />
  );
}

interface Unmapped {
  headers: string[];
  mapping: Record<string, string | null>;
}

function Upload(props: { reports: Report[] }) {
  const navigate = useNavigate();
  const format = useApi<ReportFormat>("/reconciliation/format");
  // Set once a file's own column names weren't recognized.
  const [unmapped, setUnmapped] = useState<Unmapped | null>(null);
  const upload = useSend<Reconciliation>((result) => navigate(`/reconciliation/${result.id}`));

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (upload.isPending) return;
    const body = new FormData(event.currentTarget);
    if (unmapped) body.set("mapping", JSON.stringify(unmapped.mapping));
    upload.mutate(
      { path: "/reconciliation/reports", body },
      {
        onError: (error) => {
          if (error instanceof ApiError && error.code === "column_not_mapped") {
            setUnmapped(error.details as Unmapped);
          }
        },
      },
    );
  };
  const { error } = upload;
  const earlier =
    error instanceof ApiError && error.code === "duplicate_report"
      ? props.reports.find((r) => r.id === (error.details as { report_id: number }).report_id)
          ?.comparisons[0]
      : undefined;

  return (
    <Panel title="Compare a report">
      <form className="form" onSubmit={submit}>
        <Field label="Aging report (CSV)" wide hint="A customer aging summary: one row per customer.">
          <input
            name="file"
            type="file"
            accept=".csv,text/csv"
            required
            onChange={() => {
              setUnmapped(null); // Another file has other columns.
              upload.reset();
            }}
          />
        </Field>
        <Field label="Reporting date" hint="The “as of” date of the report, not the day you exported it.">
          <input name="as_of" type="date" required min="1990-01-01" max="2100-12-31" />
        </Field>
        <Field label="Currency" hint="One currency per report.">
          <input
            name="currency"
            required
            maxLength={3}
            pattern="[A-Za-z]{3}"
            title="Three letters, such as USD"
            autoComplete="off"
          />
        </Field>
        <Field
          label="What the balances mean"
          wide
          hint="Most aging summaries subtract unapplied payments and credits. If you aren't sure, look for negative lines in the detailed report."
        >
          <select name="basis" required defaultValue="">
            <option value="" disabled>
              Choose what the report shows
            </option>
            <option value="net_of_unapplied">
              Open invoices, less unapplied payments and credits
            </option>
            <option value="open_invoices">Open invoices only, nothing unapplied subtracted</option>
          </select>
        </Field>
        <Field label="Aged by" hint="Ages are only compared for reports aged by due date.">
          <select name="aged_by" defaultValue="unknown">
            <Options
              values={["unknown", "due_date", "invoice_date"]}
              names={{ unknown: "I don't know" }}
            />
          </select>
        </Field>
        <Field label="How dates are written">
          <select name="date_format">
            <Options values={DATE_FORMATS} names={DATE_NAMES} />
          </select>
        </Field>
        {unmapped &&
          format.data?.columns.map((column) => (
            <Field
              key={column.name}
              label={`Column for ${column.label}${column.required ? " (required)" : ""}`}
            >
              <select
                value={unmapped.mapping[column.name] ?? ""}
                onChange={(e) =>
                  setUnmapped({
                    ...unmapped,
                    mapping: { ...unmapped.mapping, [column.name]: e.target.value || null },
                  })
                }
              >
                <option value="">Not in the file</option>
                {unmapped.headers.map((header) => (
                  <option key={header}>{header}</option>
                ))}
              </select>
            </Field>
          ))}
        <ErrorText error={error} />
        {earlier && (
          <p className="field-wide">
            <Link to={`/reconciliation/${earlier.id}`}>Open the earlier comparison</Link>
          </p>
        )}
        <div className="actions">
          <button type="submit" className="primary" disabled={upload.isPending}>
            {upload.isPending ? "Comparing…" : "Compare"}
          </button>
        </div>
      </form>
      {format.data && (
        <DataTable
          caption="Columns of an aging report"
          rows={format.data.columns}
          rowKey={(c) => c.name}
          empty=""
          columns={[
            {
              key: "name",
              header: "Column",
              render: (c) => (
                <>
                  {c.name}
                  {c.required && <span className="cell-note">Required</span>}
                </>
              ),
            },
            { key: "description", header: "Meaning", render: (c) => c.description },
          ]}
        />
      )}
    </Panel>
  );
}

export function ReconciliationPage() {
  const { id } = useParams();
  const query = useApi<Reconciliation>(`/reconciliation/comparisons/${id}`);
  return (
    <Loaded query={query}>
      {(result) => (
        <Page
          title={result.report.filename}
          subtitle={
            <>
              Customer balances as of {formatDate(result.report.as_of)} in {result.report.currency}.
              Compared by {result.created_by} on {formatDateTime(result.created_at)}.{" "}
              <Link to="/reconciliation">All reports</Link>
            </>
          }
          actions={<CompareAgain result={result} />}
        >
          <Result key={result.id} result={result} />
        </Page>
      )}
    </Loaded>
  );
}

function CompareAgain(props: { result: Reconciliation }) {
  const navigate = useNavigate();
  const send = useSend<Reconciliation>((again) => navigate(`/reconciliation/${again.id}`));
  return (
    <>
      <ErrorText error={send.error} />
      <button
        type="button"
        disabled={send.isPending}
        onClick={() =>
          send.mutate({ path: `/reconciliation/reports/${props.result.report.id}/comparisons` })
        }
      >
        {send.isPending ? "Comparing…" : "Compare again with current records"}
      </button>
    </>
  );
}

const EXPLAIN: Record<string, string> = {
  matched: "The same balance on both sides",
  different: "A balance on both sides, and they aren't equal",
  not_in_report: "A balance here, and no row in the report",
  no_records: "A row in the report, and nothing in this currency here",
  unknown_customer: "The report's customer ID doesn't exist here",
  duplicate_in_report: "Not compared: it isn't clear which row counts",
  unreadable_in_report: "Not compared: the report's figure is missing or not valid",
};

function Result(props: { result: Reconciliation }) {
  const { result } = props;
  const { report } = result;
  const { currency } = report;
  const [show, setShow] = useState(result.to_review > 0 ? "review" : "all");
  const lines = result.lines.filter(
    (l) => show === "all" || (show === "review" ? l.status !== "matched" : l.status === show),
  );
  return (
    <>
      {result.records_changed_since && (
        <p className="notice notice-warning">
          Records were imported or corrected after this comparison. It still shows the figures of
          that moment. Compare again to use the current records.
        </p>
      )}
      {!result.is_complete && (
        <p className="notice notice-warning">
          Some rows of the report couldn&apos;t be compared, so the totals below don&apos;t cover
          the whole report. They are listed as “several rows”, “can&apos;t be read” or without a
          customer.
        </p>
      )}
      {report.notices.map((notice) => (
        <p key={notice.code} className={`notice ${TONE[notice.severity]}`}>
          {notice.message}
        </p>
      ))}
      <div className="stats">
        <Stat name="Report" note={label(report.basis)}>
          <Money amount={result.report_total} currency={currency} />
        </Stat>
        <Stat name="Calculated here" note="Same date, currency and meaning">
          <Money amount={result.calculated_total} currency={currency} />
        </Stat>
        <Stat name="Difference" note="Report minus calculated">
          <Change amount={result.difference} currency={currency} />
        </Stat>
        <Stat name="Customers that match" note={`of ${result.matched + result.to_review}`}>
          {result.matched}
        </Stat>
        <Stat name="Customers to review" note="A difference isn't proof of an error">
          {result.to_review}
        </Stat>
      </div>
      <Panel title="Where the difference comes from" flush>
        <DataTable
          caption="Totals by result"
          rows={result.groups}
          rowKey={(g) => g.status}
          empty="Neither side has a balance."
          columns={[
            { key: "status", header: "Result", render: (g) => <Badge value={g.status} /> },
            {
              key: "meaning",
              header: "Meaning",
              render: (g) => EXPLAIN[g.status],
              footer: "Total",
            },
            {
              key: "customers",
              header: "Customers",
              numeric: true,
              render: (g) => g.customers,
              footer: result.matched + result.to_review,
            },
            {
              key: "report",
              header: "Report",
              money: true,
              render: (g) => <Money amount={g.report} currency={currency} />,
              footer: <Money amount={result.report_total} currency={currency} />,
            },
            {
              key: "calculated",
              header: "Calculated here",
              money: true,
              render: (g) => <Money amount={g.calculated} currency={currency} />,
              footer: <Money amount={result.calculated_total} currency={currency} />,
            },
            {
              key: "difference",
              header: "Difference",
              money: true,
              render: (g) => <Change amount={g.difference} currency={currency} />,
              footer: <Change amount={result.difference} currency={currency} />,
            },
          ]}
        />
        {result.zero_not_listed > 0 && (
          <p className="panel-body muted">
            {plural(result.zero_not_listed, "customer")} with a zero balance here{" "}
            {result.zero_not_listed === 1 ? "isn't" : "aren't"} in the report. Reports usually leave
            them out, so they aren&apos;t counted as differences.
          </p>
        )}
      </Panel>
      <Panel title="Customers" flush aside={plural(lines.length, "customer")}>
        <div className="panel-body filters">
          <Field label="Show">
            <select value={show} onChange={(e) => setShow(e.target.value)}>
              <option value="review">To review</option>
              <option value="all">All customers</option>
              <Options
                values={result.groups.map((g) => g.status)}
                names={Object.fromEntries(result.groups.map((g) => [g.status, label(g.status)]))}
              />
            </select>
          </Field>
        </div>
        <LineTable result={result} lines={lines} />
      </Panel>
      <div className="columns">
        <Comparisons report={report} current={result.id} />
        <OriginalRows report={report} />
      </div>
    </>
  );
}

function Stat(props: { name: string; note: string; children: ReactNode }) {
  return (
    <div className="stat">
      <span className="stat-label">{props.name}</span>
      <span className="stat-value">{props.children}</span>
      <span className="stat-note">{props.note}</span>
    </div>
  );
}

function LineTable(props: { result: Reconciliation; lines: ReconciliationLine[] }) {
  const { result } = props;
  const { currency } = result.report;
  return (
    <DataTable
      caption="Balance of each customer in the report and here"
      rows={props.lines}
      rowKey={(l) => l.id}
      empty="No customers match."
      columns={[
        {
          key: "customer",
          header: "Customer",
          render: (l) => (
            <>
              <Link to={`/reconciliation/${result.id}/lines/${l.id}`}>
                {l.customer_name ?? l.customer_code}
              </Link>
              <span className="cell-note">{l.customer_code}</span>
            </>
          ),
          sort: (l) => l.customer_name ?? l.customer_code,
        },
        {
          key: "status",
          header: "Result",
          render: (l) => <Badge value={l.status} />,
          sort: (l) => l.status,
        },
        {
          key: "report",
          header: "Report",
          money: true,
          render: (l) => <Money amount={l.report} currency={currency} />,
          sort: (l) => l.report,
        },
        {
          key: "calculated",
          header: "Calculated here",
          money: true,
          render: (l) => <Money amount={l.calculated} currency={currency} />,
          sort: (l) => l.calculated,
        },
        {
          key: "difference",
          header: "Difference",
          money: true,
          render: (l) => <Change amount={l.difference} currency={currency} />,
          sort: (l) => l.difference,
        },
        {
          key: "hint",
          header: "Possible explanation",
          render: (l) => l.hint ?? <span className="muted">—</span>,
        },
      ]}
    />
  );
}

function Comparisons(props: { report: Report; current: number }) {
  const { report } = props;
  return (
    <Panel title="Comparisons of this report" flush>
      <DataTable<ReconciliationSummary>
        caption="Comparisons of this report"
        rows={report.comparisons}
        rowKey={(c) => c.id}
        empty=""
        columns={[
          {
            key: "when",
            header: "Compared",
            render: (c) =>
              c.id === props.current ? (
                `${formatDateTime(c.created_at)} (shown)`
              ) : (
                <Link to={`/reconciliation/${c.id}`}>{formatDateTime(c.created_at)}</Link>
              ),
          },
          { key: "who", header: "By", render: (c) => c.created_by },
          { key: "review", header: "To review", numeric: true, render: (c) => c.to_review },
          {
            key: "difference",
            header: "Difference",
            money: true,
            render: (c) => <Change amount={c.difference} currency={report.currency} />,
          },
        ]}
      />
    </Panel>
  );
}

function OriginalRows(props: { report: Report }) {
  const { report } = props;
  const [open, setOpen] = useState(false);
  const query = useApi<ReportRow[]>(
    `/reconciliation/reports/${report.id}/rows`,
    {},
    { enabled: open },
  );
  return (
    <Panel
      title="Original report"
      flush
      aside={
        <button type="button" aria-expanded={open} onClick={() => setOpen((on) => !on)}>
          {open ? "Hide rows" : `Show ${plural(report.total_rows, "row")}`}
        </button>
      }
    >
      <p className="panel-body muted">
        Uploaded by {report.created_by} on {formatDateTime(report.created_at)} and kept exactly as it
        was.
        {report.rows_without_customer > 0 &&
          ` ${plural(report.rows_without_customer, "row")} without a customer ID couldn't be compared.`}
      </p>
      {open && (
        <Loaded query={query}>
          {(rows) => (
            <DataTable
              caption="Rows of the report as uploaded"
              rows={rows}
              rowKey={(r) => r.id}
              empty="The report has no rows."
              columns={[
                { key: "n", header: "Row", numeric: true, render: (r) => r.row_number },
                {
                  key: "status",
                  header: "Read as",
                  render: (r) => (
                    <>
                      <Badge value={r.status} />
                      {r.issues.map((issue) => (
                        <span className="cell-note" key={issue.code}>
                          {issue.message}
                        </span>
                      ))}
                    </>
                  ),
                },
                ...Object.keys(rows[0]?.raw ?? {}).map((header) => ({
                  key: `raw-${header}`,
                  header,
                  render: (r: ReportRow) => r.raw[header] ?? "",
                })),
              ]}
            />
          )}
        </Loaded>
      )}
    </Panel>
  );
}

const PARTS = [
  "outstanding",
  "over_applied",
  "unapplied_payments",
  "unapplied_credits",
  "over_allocated",
  "net",
];

export function ReconciliationLinePage() {
  const { id, lineId } = useParams();
  const query = useApi<ReconciliationLineDetail>(
    `/reconciliation/comparisons/${id}/lines/${lineId}`,
  );
  return (
    <Loaded query={query}>
      {(line) => (
        <Page
          title={line.customer_name ?? line.customer_code}
          subtitle={
            <>
              {line.customer_code}, as of {formatDate(line.as_of)}.{" "}
              <Link to={`/reconciliation/${id}`}>Back to the comparison</Link>
            </>
          }
        >
          <LineDetail line={line} />
        </Page>
      )}
    </Loaded>
  );
}

function LineDetail(props: { line: ReconciliationLineDetail }) {
  const { line } = props;
  const { currency } = line;
  const usesNet = line.basis === "net_of_unapplied";
  const compared = usesNet ? "net" : "outstanding";
  return (
    <>
      <div className="stats">
        <Stat name="Result" note={EXPLAIN[line.status] ?? ""}>
          <Badge value={line.status} />
        </Stat>
        <Stat name="Report" note={label(line.basis)}>
          <Money amount={line.report} currency={currency} />
        </Stat>
        <Stat name="Calculated here" note={usesNet ? "Net receivable" : "Outstanding invoices"}>
          <Money amount={line.calculated} currency={currency} />
        </Stat>
        <Stat name="Difference" note="Report minus calculated">
          <Change amount={line.difference} currency={currency} />
        </Stat>
      </div>
      {line.calculated_now !== line.calculated && (
        <p className="notice notice-warning">
          <span>
            Records were imported or corrected since. The balance for the same date is now{" "}
            <Money amount={line.calculated_now} currency={currency} />. This page shows what was
            compared then.
          </span>
        </p>
      )}
      <Panel title="Possible explanations">
        {line.hints.length === 0 ? (
          <p className="muted">
            {line.status === "matched"
              ? "Both sides agree, so there is nothing to explain."
              : "Nothing in the records points to a cause. Compare the open items below with the detailed report in your accounting system."}
          </p>
        ) : (
          <>
            <ul className="log">
              {line.hints.map((hint) => (
                <li key={hint.code + hint.text}>{hint.text}</li>
              ))}
            </ul>
            <p className="muted">
              These come from comparing figures. They show where to look first, and don&apos;t prove
              that either side is wrong.
            </p>
          </>
        )}
      </Panel>
      <div className="columns">
        <div className="stack">
          <Panel
            title="What the calculated balance is made of"
            flush
            aside={line.customer_id && <Link to={`/customers/${line.customer_id}`}>Customer</Link>}
          >
            <DataTable
              caption="Records with an open amount on the reporting date"
              rows={line.records}
              rowKey={(r) => `${r.type}-${r.id}`}
              empty="No record here had an open amount in this currency on that date."
              columns={[
                {
                  key: "record",
                  header: "Record",
                  render: (r) => (
                    <>
                      <RecordLink record={r} withType />
                      {r.corrected_since && (
                        <span className="cell-note">Corrected since this comparison</span>
                      )}
                    </>
                  ),
                  sort: (r) => r.label,
                },
                {
                  key: "date",
                  header: "Date",
                  render: (r) => <span className="nowrap">{formatDate(r.dated_on)}</span>,
                  sort: (r) => r.dated_on,
                },
                {
                  key: "due",
                  header: "Due",
                  render: (r) => <span className="nowrap">{formatDate(r.due_on)}</span>,
                  sort: (r) => r.due_on,
                },
                {
                  key: "amount",
                  header: "Amount",
                  money: true,
                  render: (r) => <Money amount={r.amount} currency={currency} />,
                  sort: (r) => r.amount,
                },
                {
                  key: "open",
                  header: "Open",
                  money: true,
                  render: (r) => <Money amount={r.open_amount} currency={currency} />,
                  sort: (r) => r.open_amount,
                },
              ]}
            />
            {Object.keys(line.parts).length > 0 && (
              <div className="panel-body">
                <Facts
                  items={PARTS.filter(
                    (name) => name === compared || !isZero(line.parts[name] ?? "0"),
                  ).map((name) => [
                    name === compared ? `${label(name)} (compared)` : label(name),
                    <Money key={name} amount={line.parts[name] ?? null} currency={currency} />,
                  ])}
                />
                {!usesNet && (
                  <p className="muted">
                    This report shows open invoices only, so unapplied payments and credits are
                    listed but not subtracted.
                  </p>
                )}
              </div>
            )}
          </Panel>
        </div>
        <div className="stack">
          <Panel title="Rows of the report">
            {line.report_rows.length === 0 && (
              <p className="muted">The report has no row for this customer ID.</p>
            )}
            {line.report_rows.map((row) => (
              <div key={row.id} className="stack">
                <h3>Row {row.row_number}, as uploaded</h3>
                <RawRow raw={row.raw} />
                {row.issues.map((issue) => (
                  <p key={issue.code} className={`notice ${TONE[issue.severity]}`}>
                    {issue.message}
                  </p>
                ))}
              </div>
            ))}
          </Panel>
          {line.buckets.length > 0 && (
            <Panel title="By age" flush>
              <DataTable
                caption="Balance by age in the report and here"
                rows={line.buckets}
                rowKey={(b) => b.bucket}
                empty=""
                columns={[
                  { key: "bucket", header: "Age", render: (b) => label(b.bucket) },
                  {
                    key: "report",
                    header: "Report",
                    money: true,
                    render: (b) => <Money amount={b.report} currency={currency} />,
                  },
                  {
                    key: "calculated",
                    header: "Calculated here",
                    money: true,
                    render: (b) => <Money amount={b.calculated} currency={currency} />,
                  },
                ]}
              />
              {!line.buckets_comparable && (
                <p className="panel-body muted">
                  These are shown for information only. The report may count age or unapplied money
                  in another way.
                </p>
              )}
            </Panel>
          )}
        </div>
      </div>
    </>
  );
}
