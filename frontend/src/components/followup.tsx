/** Correspondence and promises to pay, on task and customer pages. */
import type { Correspondence, PromiseToPay, Task } from "../api/types";
import { formatDate, label } from "../lib/format";
import { useSend, useWorkspace } from "../lib/workspace";
import { DataTable } from "./DataTable";
import { Options, SendForm } from "./forms";
import { Badge, Empty, ErrorText, Field, Money, RecordLink } from "./ui";

interface Links {
  customer_id: number;
  invoice_id?: number | null;
  task_id?: number;
}

export function CorrespondenceList(props: { items: Correspondence[] }) {
  const { asOf } = useWorkspace();
  const send = useSend();
  if (props.items.length === 0) return <Empty>No contact has been recorded.</Empty>;
  return (
    <div className="panel-body">
      <ul className="log">
        {props.items.map((item) => (
          <li key={item.id}>
            <strong>{item.subject ?? label(item.channel)}</strong>
            <p className="prose">{item.body}</p>
            <span className="muted">
              {item.status === "draft"
                ? "Draft, not sent"
                : `${label(item.channel)}, ${item.direction}, ${formatDate(item.occurred_on)}`}
              {item.contact && ` with ${item.contact}`}. Recorded by {item.created_by}.
            </span>
            {item.status === "draft" && (
              <div className="actions">
                <button
                  type="button"
                  disabled={send.isPending}
                  onClick={() =>
                    send.mutate({
                      path: `/correspondence/${item.id}/log`,
                      body: { occurred_on: asOf },
                    })
                  }
                >
                  I sent this on {formatDate(asOf)}
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
      <ErrorText error={send.error} />
    </div>
  );
}

export function CorrespondenceForm(props: { links: Links }) {
  const { asOf } = useWorkspace();
  return (
    <SendForm
      submit="Save"
      path="/correspondence"
      toBody={(values) => ({
        ...props.links,
        ...values,
        occurred_on: values.status === "draft" ? null : values.occurred_on,
      })}
    >
      <Field label="Record as" hint="Nothing is sent from here.">
        <select name="status" defaultValue="logged">
          <Options
            values={["logged", "draft"]}
            names={{ logged: "Contact that took place", draft: "Draft to send later" }}
          />
        </select>
      </Field>
      <Field label="Channel">
        <select name="channel" defaultValue="email">
          <Options values={["email", "phone", "letter", "meeting", "other"]} />
        </select>
      </Field>
      <Field label="Direction">
        <select name="direction" defaultValue="outbound">
          <Options
            values={["outbound", "inbound"]}
            names={{ outbound: "From us", inbound: "From the customer" }}
          />
        </select>
      </Field>
      <Field label="Date" hint="Ignored for a draft.">
        <input name="occurred_on" type="date" defaultValue={asOf} />
      </Field>
      <Field label="Contact person">
        <input name="contact" maxLength={300} />
      </Field>
      <Field label="Subject">
        <input name="subject" maxLength={300} />
      </Field>
      <Field label="What was said" wide>
        <textarea name="body" required maxLength={10000} />
      </Field>
    </SendForm>
  );
}

export function PromiseTable(props: { items: PromiseToPay[]; withCustomer?: boolean }) {
  const { asOf } = useWorkspace();
  const send = useSend();
  return (
    <>
      <DataTable
        caption="Promises to pay"
        rows={props.items}
        rowKey={(r) => r.id}
        empty="No promises to pay are recorded."
        columns={[
          {
            key: "customer",
            header: props.withCustomer ? "Customer" : "Invoice",
            render: (r) => <RecordLink record={props.withCustomer ? r.customer : r.invoice} />,
          },
          { key: "promised_on", header: "Promised on", render: (r) => formatDate(r.promised_on) },
          {
            key: "expected_on",
            header: "Payment expected",
            render: (r) => (
              <>
                {formatDate(r.expected_on)}{" "}
                {r.status === "open" && r.expected_on < asOf && <Badge value="overdue" />}
              </>
            ),
          },
          {
            key: "amount",
            header: "Amount",
            money: true,
            render: (r) => <Money amount={r.amount} currency={r.currency} />,
          },
          {
            key: "status",
            header: "Status",
            render: (r) => (
              <select
                aria-label={`Status of the promise for ${formatDate(r.expected_on)}`}
                value={r.status}
                disabled={send.isPending}
                onChange={(event) =>
                  send.mutate({
                    path: `/promises/${r.id}/status`,
                    body: { status: event.target.value },
                  })
                }
              >
                <Options values={["open", "kept", "broken", "cancelled"]} />
              </select>
            ),
          },
        ]}
      />
      <ErrorText error={send.error} />
    </>
  );
}

export function PromiseForm(props: { links: Links }) {
  const { asOf, current } = useWorkspace();
  return (
    <SendForm
      submit="Record promise"
      path="/promises"
      toBody={(values) => ({ ...props.links, ...values })}
    >
      <Field label="Amount">
        <input name="amount" required inputMode="decimal" placeholder="1,500.00" maxLength={40} />
      </Field>
      <Field label="Currency">
        <input
          name="currency"
          required
          defaultValue={current.organization.base_currency}
          pattern="[A-Z]{3}"
          title="Three capital letters, such as USD"
        />
      </Field>
      <Field label="Promised on">
        <input name="promised_on" type="date" required defaultValue={asOf} />
      </Field>
      <Field label="Payment expected">
        <input name="expected_on" type="date" required />
      </Field>
      <Field label="Note" wide>
        <input name="note" maxLength={1000} />
      </Field>
    </SendForm>
  );
}

/** A task's customer and invoice, for whatever is recorded from it. */
export function linksOf(task: Task): Links | null {
  return task.customer
    ? { customer_id: task.customer.id, invoice_id: task.invoice?.id ?? null, task_id: task.id }
    : null;
}
