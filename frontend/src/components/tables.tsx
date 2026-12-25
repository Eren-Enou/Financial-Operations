/** Tables that appear on more than one page. */
import { Link } from "react-router-dom";
import type { ExceptionRow, InvoiceRow, SettlementRow, Task } from "../api/types";
import { formatDate, label, plural } from "../lib/format";
import { useWorkspace } from "../lib/workspace";
import { type Column, DataTable } from "./DataTable";
import { Badge, Money, RecordLink } from "./ui";

export function pastDue(days: number | null, open: boolean): string {
  if (days === null) return "Unknown";
  return open && days > 0 ? String(days) : "—";
}

export function invoiceColumns(withCustomer: boolean): Column<InvoiceRow>[] {
  const columns: (Column<InvoiceRow> | false)[] = [
    {
      key: "number",
      header: "Invoice",
      render: (r) => (
        <Link className="nowrap" to={`/invoices/${r.id}`}>
          {r.number}
        </Link>
      ),
      sort: (r) => r.number,
    },
    withCustomer && {
      key: "customer",
      header: "Customer",
      render: (r) => <Link to={`/customers/${r.customer_id}`}>{r.customer_name}</Link>,
      sort: (r) => r.customer_name,
    },
    {
      key: "issued_on",
      header: "Issued",
      render: (r) => <span className="nowrap">{formatDate(r.issued_on)}</span>,
      sort: (r) => r.issued_on,
    },
    {
      key: "due_on",
      header: "Due",
      render: (r) =>
        r.due_on ? (
          <span className="nowrap">{formatDate(r.due_on)}</span>
        ) : (
          <Badge value="medium">No due date</Badge>
        ),
      sort: (r) => r.due_on,
    },
    {
      key: "days_past_due",
      header: "Days past due",
      numeric: true,
      render: (r) => pastDue(r.days_past_due, r.outstanding !== "0" && r.status !== "paid"),
      sort: (r) => r.days_past_due,
    },
    {
      key: "status",
      header: "Status",
      render: (r) => <Badge value={r.status} />,
    },
    {
      key: "amount",
      header: "Invoiced",
      money: true,
      render: (r) => <Money amount={r.amount} currency={r.currency} />,
      sort: (r) => r.amount,
    },
    {
      key: "paid",
      header: "Paid",
      money: true,
      render: (r) => <Money amount={r.paid} currency={r.currency} dim />,
    },
    {
      key: "credited",
      header: "Credited",
      money: true,
      render: (r) => <Money amount={r.credited} currency={r.currency} dim />,
    },
    {
      key: "outstanding",
      header: "Outstanding",
      money: true,
      render: (r) => <Money amount={r.outstanding} currency={r.currency} dim />,
      sort: (r) => r.outstanding,
    },
  ];
  return columns.filter((c) => c !== false);
}

export function settlementColumns(withCustomer: boolean): Column<SettlementRow>[] {
  const columns: (Column<SettlementRow> | false)[] = [
    {
      key: "external_id",
      header: "Record",
      render: (r) => <Link to={`/settlements/${r.kind}/${r.id}`}>{r.external_id}</Link>,
      sort: (r) => r.external_id,
    },
    { key: "kind", header: "Type", render: (r) => label(r.kind) },
    withCustomer && {
      key: "customer",
      header: "Customer",
      render: (r) => <Link to={`/customers/${r.customer_id}`}>{r.customer_name}</Link>,
      sort: (r) => r.customer_name,
    },
    {
      key: "dated_on",
      header: "Date",
      render: (r) => <span className="nowrap">{formatDate(r.dated_on)}</span>,
      sort: (r) => r.dated_on,
    },
    {
      key: "reference",
      header: "Reference",
      render: (r) => r.reference ?? <span className="muted">—</span>,
    },
    {
      key: "amount",
      header: "Amount",
      money: true,
      render: (r) => <Money amount={r.amount} currency={r.currency} />,
      sort: (r) => r.amount,
    },
    {
      key: "applied",
      header: "Applied",
      money: true,
      render: (r) => <Money amount={r.applied} currency={r.currency} dim />,
    },
    {
      key: "unapplied",
      header: "Unapplied",
      money: true,
      render: (r) => <Money amount={r.unapplied} currency={r.currency} dim />,
      sort: (r) => r.unapplied,
    },
  ];
  return columns.filter((c) => c !== false);
}

const SEVERITY = ["low", "medium", "high", "critical"];
const PRIORITY = ["low", "normal", "high", "urgent"];

export function ExceptionTable(props: { rows: ExceptionRow[]; empty: string; brief?: boolean }) {
  const columns: (Column<ExceptionRow> | false)[] = [
    {
      key: "severity",
      header: "Severity",
      render: (r) => <Badge value={r.severity} />,
      sort: (r) => SEVERITY.indexOf(r.severity),
    },
    {
      key: "title",
      header: "Exception",
      render: (r) => (
        <>
          <Link to={`/exceptions/${r.id}`}>{r.title}</Link>
          {!r.is_current && <span className="cell-note">No longer detected</span>}
          {r.is_current && r.recurrences > 0 && (
            <span className="cell-note">Came back {plural(r.recurrences, "time")}</span>
          )}
        </>
      ),
      sort: (r) => r.title,
    },
    {
      key: "customer",
      header: "Customer",
      render: (r) =>
        r.customer_id ? <Link to={`/customers/${r.customer_id}`}>{r.customer_name}</Link> : "—",
      sort: (r) => r.customer_name,
    },
    !props.brief && {
      key: "classification",
      header: "Finding",
      render: (r) => label(r.classification),
      sort: (r) => r.classification,
    },
    !props.brief && {
      key: "first_detected_on",
      header: "First detected",
      render: (r) => <span className="nowrap">{formatDate(r.first_detected_on)}</span>,
      sort: (r) => r.first_detected_on,
    },
    {
      key: "status",
      header: "Status",
      render: (r) => <Badge value={r.status} />,
      sort: (r) => r.status,
    },
    {
      key: "amount",
      header: "Amount",
      money: true,
      render: (r) => <Money amount={r.amount} currency={r.currency} />,
      sort: (r) => r.amount,
    },
  ];
  return (
    <DataTable
      caption="Financial exceptions"
      columns={columns.filter((c) => c !== false)}
      rows={props.rows}
      rowKey={(r) => r.id}
      empty={props.empty}
    />
  );
}

export function TaskTable(props: { rows: Task[]; empty: string; brief?: boolean }) {
  const { asOf } = useWorkspace();
  const columns: (Column<Task> | false)[] = [
    {
      key: "title",
      header: "Task",
      render: (r) => <Link to={`/tasks/${r.id}`}>{r.title}</Link>,
      sort: (r) => r.title,
    },
    !props.brief && {
      key: "customer",
      header: "Customer",
      render: (r) => <RecordLink record={r.customer} />,
      sort: (r) => r.customer?.label ?? null,
    },
    {
      key: "assignee",
      header: "Assigned to",
      render: (r) => r.assignee ?? <span className="muted">Nobody</span>,
      sort: (r) => r.assignee,
    },
    {
      key: "priority",
      header: "Priority",
      render: (r) => <Badge value={r.priority} />,
      sort: (r) => PRIORITY.indexOf(r.priority),
    },
    {
      key: "status",
      header: "Status",
      render: (r) => <Badge value={r.status} />,
      sort: (r) => r.status,
    },
    {
      key: "due_on",
      header: "Due",
      render: (r) => (
        <span className="nowrap">
          {formatDate(r.due_on)}{" "}
          {r.status !== "resolved" && r.due_on && r.due_on < asOf && <Badge value="overdue" />}
        </span>
      ),
      sort: (r) => r.due_on,
    },
  ];
  return (
    <DataTable
      caption="Tasks"
      columns={columns.filter((c) => c !== false)}
      rows={props.rows}
      rowKey={(r) => r.id}
      empty={props.empty}
    />
  );
}
