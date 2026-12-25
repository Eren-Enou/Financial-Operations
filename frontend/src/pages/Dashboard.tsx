import { useState } from "react";
import { Link } from "react-router-dom";
import { toQuery } from "../api/client";
import type { Dashboard, DetectionRun } from "../api/types";
import { AgingChart } from "../components/AgingChart";
import { DataTable } from "../components/DataTable";
import { PromiseTable } from "../components/followup";
import { ExceptionTable, TaskTable } from "../components/tables";
import { Badge, Empty, ErrorText, Loaded, Money, Page, Panel, recordPath } from "../components/ui";
import { formatDate, formatDateTime, formatMoney, label, plural } from "../lib/format";
import { useApi, useSend, useWorkspace } from "../lib/workspace";

export function CheckButton() {
  const { asOf } = useWorkspace();
  const run = useSend<DetectionRun>();
  return (
    <>
      <ErrorText error={run.error} />
      <button
        type="button"
        disabled={run.isPending}
        onClick={() => run.mutate({ path: "/exceptions/run", body: { as_of: asOf } })}
      >
        {run.isPending ? "Checking…" : `Check records as of ${formatDate(asOf)}`}
      </button>
    </>
  );
}

export function LastRun(props: { run: DetectionRun | null }) {
  const { run } = props;
  if (!run) return <>Records haven't been checked yet.</>;
  return (
    <>
      Last checked {formatDateTime(run.created_at)}, as of {formatDate(run.as_of)}: {run.new_count}{" "}
      new, {run.continuing_count} continuing, {run.cleared_count} no longer detected.
    </>
  );
}

/** Balances follow the reporting date at once. Exceptions only do after a check. */
export function DateMismatch(props: { run: DetectionRun | null }) {
  const { asOf } = useWorkspace();
  if (!props.run || props.run.as_of === asOf) return null;
  return (
    <p className="notice notice-warning">
      Exceptions are as of {formatDate(props.run.as_of)}, not the reporting date. To bring them in
      line, check the records as of {formatDate(asOf)}.
    </p>
  );
}

export function DashboardPage() {
  const { asOf, current } = useWorkspace();
  const query = useApi<Dashboard>("/dashboard", { as_of: asOf });
  return (
    <Page
      title={current.organization.name}
      subtitle={query.data && <LastRun run={query.data.last_run} />}
      actions={<CheckButton />}
    >
      <Loaded query={query}>{(board) => <Board board={board} />}</Loaded>
    </Page>
  );
}

function Board(props: { board: Dashboard }) {
  const { board } = props;
  const { current } = useWorkspace();
  const [chosen, setChosen] = useState<string | null>(null);
  const totals =
    board.currencies.find((c) => c.currency === chosen) ??
    board.currencies.find((c) => c.currency === current.organization.base_currency) ??
    board.currencies[0];
  const severe = board.exceptions_by_severity
    .filter((s) => s.count > 0 && (s.severity === "critical" || s.severity === "high"))
    .map((s) => `${s.count} ${s.severity}`)
    .join(", ");

  return (
    <>
      <DateMismatch run={board.last_run} />
      <div className="stats">
        <Link className="stat" to="/exceptions">
          <span className="stat-label">Exceptions needing attention</span>
          <span className="stat-value">{board.open_exceptions}</span>
          <span className="stat-note">{severe || "None are critical or high"}</span>
        </Link>
        <Link className="stat" to="/tasks">
          <span className="stat-label">Outstanding tasks</span>
          <span className="stat-value">{board.open_tasks}</span>
          <span className="stat-note">
            {board.overdue_tasks} overdue, {board.unassigned_tasks} unassigned
          </span>
        </Link>
        {totals && (
          <>
            <Link
              className="stat"
              to={`/receivables/invoices${toQuery({ currency: totals.currency })}`}
            >
              <span className="stat-label">Outstanding receivables</span>
              <span className="stat-value">
                {formatMoney(totals.outstanding, totals.currency)}
              </span>
              <span className="stat-note">{plural(totals.open_invoices, "open invoice")}</span>
            </Link>
            <Link
              className="stat"
              to={`/receivables/invoices${toQuery({ view: "overdue", currency: totals.currency })}`}
            >
              <span className="stat-label">Overdue receivables</span>
              <span className="stat-value">{formatMoney(totals.overdue, totals.currency)}</span>
              <span className="stat-note">
                {plural(totals.overdue_invoices, "overdue invoice")}
              </span>
            </Link>
          </>
        )}
      </div>

      <div className="columns columns-main">
        <div className="stack">
          <Panel
            title="Needs attention"
            flush
            aside={
              <>
                {board.cleared_exceptions > 0 && (
                  <>
                    <Link to="/exceptions?state=cleared">
                      {board.cleared_exceptions} no longer detected
                    </Link>
                    {" · "}
                  </>
                )}
                <Link to="/exceptions">All {board.open_exceptions}</Link>
              </>
            }
          >
            <ExceptionTable brief rows={board.top_exceptions} empty="Nothing needs attention." />
          </Panel>
          <Panel title="Next tasks" flush aside={<Link to="/tasks">All tasks</Link>}>
            <TaskTable brief rows={board.next_tasks} empty="No outstanding tasks." />
          </Panel>
          {board.promises_past_due.length > 0 && (
            <Panel title="Promises past their date" flush>
              <PromiseTable withCustomer items={board.promises_past_due} />
            </Panel>
          )}
          <Panel title="Recent accounting activity" flush>
            <DataTable
              caption="Latest invoices, payments and credits up to the reporting date"
              rows={board.recent_accounting}
              rowKey={(r) => `${r.type}-${r.id}`}
              empty="No invoices, payments or credits up to the reporting date."
              columns={[
                { key: "date", header: "Date", render: (r) => formatDate(r.dated_on) },
                { key: "type", header: "Type", render: (r) => label(r.type) },
                {
                  key: "label",
                  header: "Record",
                  render: (r) => <Link to={recordPath(r)}>{r.label}</Link>,
                },
                {
                  key: "customer",
                  header: "Customer",
                  render: (r) => <Link to={`/customers/${r.customer_id}`}>{r.customer_name}</Link>,
                },
                {
                  key: "amount",
                  header: "Amount",
                  money: true,
                  render: (r) => <Money amount={r.amount} currency={r.currency} />,
                },
              ]}
            />
          </Panel>
        </div>
        <div className="stack">
          <Panel
            title="Outstanding receivables by age"
            flush
            aside={
              board.currencies.length > 1 && totals ? (
                <label>
                  <span className="visually-hidden">Currency</span>
                  <select value={totals.currency} onChange={(e) => setChosen(e.target.value)}>
                    {board.currencies.map((c) => (
                      <option key={c.currency}>{c.currency}</option>
                    ))}
                  </select>
                </label>
              ) : (
                totals?.currency
              )
            }
          >
            {totals ? (
              <AgingChart totals={totals} />
            ) : (
              <Empty>
                No records up to this reporting date. <Link to="/imports">Import records</Link>
              </Empty>
            )}
          </Panel>
          <Panel title="Open exceptions by rule" flush>
            <DataTable
              caption="Open exceptions by rule"
              rows={board.exceptions_by_rule}
              rowKey={(r) => r.rule_id}
              empty="No rules."
              columns={[
                {
                  key: "rule",
                  header: "Rule",
                  render: (r) => <Link to={`/exceptions?rule_id=${r.rule_id}`}>{r.rule_name}</Link>,
                },
                {
                  key: "count",
                  header: "Open",
                  numeric: true,
                  render: (r) => r.count,
                },
              ]}
            />
          </Panel>
          <Panel title="Recent imports" flush aside={<Link to="/imports">All imports</Link>}>
            <DataTable
              caption="Recent imports"
              rows={board.recent_imports}
              rowKey={(r) => r.id}
              empty="Nothing has been imported yet."
              columns={[
                {
                  key: "file",
                  header: "File",
                  render: (r) => <Link to={`/imports/${r.id}`}>{r.filename}</Link>,
                },
                { key: "status", header: "Status", render: (r) => <Badge value={r.status} /> },
                {
                  key: "rows",
                  header: "Accepted",
                  numeric: true,
                  render: (r) => `${r.accepted_rows} of ${r.total_rows}`,
                },
              ]}
            />
          </Panel>
          <Panel title="Workspace activity" aside={<Link to="/activity">Audit log</Link>}>
            {board.recent_activity.length === 0 && <p className="muted">No activity yet.</p>}
            <ul className="log">
              {board.recent_activity.map((event) => (
                <li key={event.id}>
                  {event.summary}
                  <span className="muted">
                    {event.actor ?? "System"}, {formatDateTime(event.created_at)}
                  </span>
                </li>
              ))}
            </ul>
          </Panel>
        </div>
      </div>
    </>
  );
}
