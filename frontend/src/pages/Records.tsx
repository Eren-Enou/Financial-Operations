/** One invoice, payment or credit: its balance explained line by line, down to the CSV row. */
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import type {
  AppliedLine,
  Exceptions,
  InvoiceDetail,
  SettlementDetail,
  SourceRecord,
  Task,
} from "../api/types";
import { RecordHistory, SourceRow } from "../components/corrections";
import { DataTable } from "../components/DataTable";
import { NewTaskForm } from "../components/forms";
import { ExceptionTable, pastDue, TaskTable } from "../components/tables";
import { Badge, Facts, Loaded, Money, Page, Panel } from "../components/ui";
import { formatDate, label } from "../lib/format";
import { useApi, useWorkspace } from "../lib/workspace";

function counted(line: AppliedLine, asOf: string): string {
  if (line.counted) return "Counted";
  if (line.unresolved_reason) return `Not counted: ${label(line.unresolved_reason).toLowerCase()}`;
  if (line.ended_on && line.ended_on <= asOf) {
    return `Not counted: voided or reversed on ${formatDate(line.ended_on)}`;
  }
  return `Not counted: takes effect after ${formatDate(asOf)}`;
}

/** A void or reversal that lies after the reporting date. */
function voided(name: string, on: string | null): [string, string][] {
  return on ? [[name, `As of ${formatDate(on)}. It counts until then.`]] : [];
}

function SourcePanel(props: { id: number }) {
  const query = useApi<SourceRecord>(`/source-records/${props.id}`);
  return (
    <Panel title="Source record">
      <Loaded query={query}>
        {(source) => (
          <SourceRow source={source} />
        )}
      </Loaded>
    </Panel>
  );
}

function RelatedExceptions(props: { type: string; id: number }) {
  const query = useApi<Exceptions>("/exceptions", {
    entity_type: props.type,
    entity_id: props.id,
  });
  return (
    <Panel title="Exceptions" flush>
      <Loaded query={query}>
        {(data) => (
          <ExceptionTable brief rows={data.rows} empty="No exceptions involve this record." />
        )}
      </Loaded>
    </Panel>
  );
}

export function InvoicePage() {
  const { id } = useParams();
  const { asOf } = useWorkspace();
  const query = useApi<InvoiceDetail>(`/invoices/${id}`, { as_of: asOf });
  return (
    <Loaded query={query}>
      {(invoice) => (
        <Page
          title={`Invoice ${invoice.number}`}
          subtitle={
            <>
              <Link to={`/customers/${invoice.customer_id}`}>{invoice.customer_name}</Link>, as of{" "}
              {formatDate(invoice.as_of)}
            </>
          }
        >
          <InvoiceBalance invoice={invoice} />
          <div className="columns">
            <div className="stack">
              <RelatedExceptions type="invoice" id={Number(id)} />
              <InvoiceTasks invoice={invoice} id={Number(id)} />
            </div>
            <div className="stack">
              <RecordHistory type="invoice" id={Number(id)} version={invoice.version} />
              <SourcePanel id={invoice.source_record_id} />
            </div>
          </div>
        </Page>
      )}
    </Loaded>
  );
}

function InvoiceBalance(props: { invoice: InvoiceDetail }) {
  const { invoice } = props;
  const { position } = invoice;
  if (!position) {
    return (
      <p className="notice notice-warning">
        {invoice.issued_on > invoice.as_of
          ? `This invoice was issued on ${formatDate(invoice.issued_on)}, after the reporting date, so it has no balance yet.`
          : `This invoice was voided as of ${formatDate(invoice.reversed_on)}, so it has no balance on this reporting date. Choose an earlier date to see what it was.`}
      </p>
    );
  }
  const { currency } = position;
  return (
    <Panel title="Balance" flush>
      <div className="panel-body">
        <Facts
          items={[
            ["Status", <Badge key="s" value={position.status} />],
            ["Issued", formatDate(invoice.issued_on)],
            [
              "Due",
              invoice.due_on ? formatDate(invoice.due_on) : <Badge key="d" value="medium">No due date</Badge>,
            ],
            ["Days past due", pastDue(position.days_past_due, position.status !== "paid")],
            ["Age", position.status === "paid" ? "—" : label(position.bucket)],
            ["Memo", invoice.memo ?? "—"],
            ...voided("Voided", invoice.reversed_on),
          ]}
        />
      </div>
      <DataTable
        caption="How the outstanding balance is calculated"
        rows={[
          { key: "amount", line: null },
          ...invoice.lines.map((line) => ({ key: String(line.allocation_id), line })),
        ]}
        rowKey={(r) => r.key}
        empty=""
        columns={[
          {
            key: "what",
            header: "Calculation",
            render: ({ line }) =>
              line ? (
                <Link to={`/settlements/${line.kind}/${line.settlement_id}`}>
                  {label(line.kind)} {line.settlement_label}
                </Link>
              ) : (
                "Invoice amount"
              ),
            footer: position.over_applied.match(/[1-9]/) ? "Over-applied" : "Outstanding",
          },
          {
            key: "effective",
            header: "Takes effect",
            render: ({ line }) => formatDate(line ? line.effective_on : invoice.issued_on),
          },
          {
            key: "counted",
            header: "On this reporting date",
            render: ({ line }) => (line ? counted(line, invoice.as_of) : "Counted"),
          },
          {
            key: "amount",
            header: "Amount",
            money: true,
            render: ({ line }) =>
              line ? (
                <span className={line.counted ? undefined : "muted"}>
                  <Money amount={`-${line.amount}`} currency={currency} />
                </span>
              ) : (
                <Money amount={position.amount} currency={currency} />
              ),
            footer: (
              <Money
                amount={position.over_applied.match(/[1-9]/) ? position.over_applied : position.outstanding}
                currency={currency}
              />
            ),
          },
        ]}
      />
    </Panel>
  );
}

function InvoiceTasks(props: { invoice: InvoiceDetail; id: number }) {
  const [adding, setAdding] = useState(false);
  const query = useApi<Task[]>("/tasks", { invoice_id: props.id });
  return (
    <Panel
      title="Tasks"
      flush
      aside={
        <button type="button" onClick={() => setAdding((on) => !on)} aria-expanded={adding}>
          {adding ? "Close" : "New task"}
        </button>
      }
    >
      {adding && (
        <div className="panel-body">
          <NewTaskForm
            title={`Follow up on invoice ${props.invoice.number}`}
            links={{ invoice_id: props.id }}
            onDone={() => setAdding(false)}
          />
        </div>
      )}
      <Loaded query={query}>
        {(tasks) => <TaskTable brief rows={tasks} empty="No tasks for this invoice." />}
      </Loaded>
    </Panel>
  );
}

export function SettlementPage() {
  const { kind = "payment", id } = useParams();
  const { asOf } = useWorkspace();
  const query = useApi<SettlementDetail>(`/settlements/${kind}/${id}`, { as_of: asOf });
  return (
    <Loaded query={query}>
      {(item) => (
        <Page
          title={`${label(item.kind)} ${item.external_id}`}
          subtitle={
            <>
              <Link to={`/customers/${item.customer_id}`}>{item.customer_name}</Link>, as of{" "}
              {formatDate(item.as_of)}
            </>
          }
        >
          {item.position ? (
            <Panel title="Where it is applied" flush>
              <div className="panel-body">
                <Facts
                  items={[
                    ["Date", formatDate(item.dated_on)],
                    [
                      "Amount",
                      <Money key="a" amount={item.position.amount} currency={item.position.currency} />,
                    ],
                    [
                      "Applied",
                      <Money key="p" amount={item.position.applied} currency={item.position.currency} />,
                    ],
                    [
                      "Unapplied",
                      <Money key="u" amount={item.position.unapplied} currency={item.position.currency} />,
                    ],
                    ["Method", item.method ?? "—"],
                    [item.kind === "payment" ? "Reference" : "Reason", item.note ?? "—"],
                    ...voided(item.kind === "payment" ? "Reversed" : "Voided", item.reversed_on),
                  ]}
                />
              </div>
              <DataTable
                caption="Invoices that it is applied to"
                rows={item.lines}
                rowKey={(r) => r.allocation_id}
                empty="It isn't applied to any invoice."
                columns={[
                  {
                    key: "invoice",
                    header: "Invoice",
                    render: (r) =>
                      r.invoice_id ? (
                        <Link to={`/invoices/${r.invoice_id}`}>{r.invoice_reference}</Link>
                      ) : (
                        `${r.invoice_reference} (as written in the file)`
                      ),
                  },
                  {
                    key: "effective",
                    header: "Takes effect",
                    render: (r) => formatDate(r.effective_on),
                  },
                  {
                    key: "counted",
                    header: "On this reporting date",
                    render: (r) => counted(r, item.as_of),
                  },
                  {
                    key: "amount",
                    header: "Amount",
                    money: true,
                    render: (r) => (
                      <Money amount={r.amount} currency={item.position?.currency ?? null} />
                    ),
                  },
                ]}
              />
            </Panel>
          ) : (
            <p className="notice notice-warning">
              {item.dated_on > item.as_of
                ? `This ${item.kind} is dated ${formatDate(item.dated_on)}, after the reporting date, so it doesn't count yet.`
                : `This ${item.kind} was ${item.kind === "payment" ? "reversed" : "voided"} as of ${formatDate(item.reversed_on)}, so it doesn't count on this reporting date. The invoices that it paid are open again.`}
            </p>
          )}
          <div className="columns">
            <RelatedExceptions type={item.kind} id={Number(id)} />
            <div className="stack">
              <RecordHistory type={item.kind} id={Number(id)} version={item.version} />
              <SourcePanel id={item.source_record_id} />
            </div>
          </div>
        </Page>
      )}
    </Loaded>
  );
}
