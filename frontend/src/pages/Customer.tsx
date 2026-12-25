import { useState } from "react";
import { useParams } from "react-router-dom";
import type { Correspondence, CustomerDetail, Exceptions, PromiseToPay, Task } from "../api/types";
import { AgingChart } from "../components/AgingChart";
import { DataTable } from "../components/DataTable";
import {
  CorrespondenceForm,
  CorrespondenceList,
  PromiseForm,
  PromiseTable,
} from "../components/followup";
import { NewTaskForm } from "../components/forms";
import { ExceptionTable, invoiceColumns, settlementColumns, TaskTable } from "../components/tables";
import { Empty, Facts, Loaded, Money, Page, Panel } from "../components/ui";
import { formatDate, plural } from "../lib/format";
import { useApi, useWorkspace } from "../lib/workspace";

type Form = "task" | "promise" | "contact" | null;

export function CustomerPage() {
  const { id } = useParams();
  const { asOf } = useWorkspace();
  const query = useApi<CustomerDetail>(`/customers/${id}`, { as_of: asOf });
  return (
    <Loaded query={query}>
      {(data) => (
        <Page
          title={data.customer.name}
          subtitle={`Customer ${data.customer.code}, as of ${formatDate(data.as_of)}`}
        >
          <Balances data={data} />
          <FollowUp customerId={data.customer.id} />
          <Panel title="Invoices" flush aside={plural(data.invoices.length, "invoice")}>
            <DataTable
              caption="Invoices"
              columns={invoiceColumns(false)}
              rows={data.invoices}
              rowKey={(r) => r.id}
              initialSort={{ key: "issued_on", descending: true }}
              empty="No invoices up to the reporting date."
            />
          </Panel>
          <Panel
            title="Payments and credits"
            flush
            aside={plural(data.settlements.length, "record")}
          >
            <DataTable
              caption="Payments and credits"
              columns={settlementColumns(false)}
              rows={data.settlements}
              rowKey={(r) => `${r.kind}-${r.id}`}
              initialSort={{ key: "dated_on", descending: true }}
              empty="No payments or credits up to the reporting date."
            />
          </Panel>
        </Page>
      )}
    </Loaded>
  );
}

function Balances(props: { data: CustomerDetail }) {
  const { customer, totals } = props.data;
  return (
    <div className="columns">
      <Panel title="Details">
        <Facts
          items={[
            ["Email", customer.email ?? "—"],
            ["Phone", customer.phone ?? "—"],
            [
              "Payment terms",
              customer.payment_terms_days === null
                ? "Not provided"
                : plural(customer.payment_terms_days, "day"),
            ],
            ...totals.flatMap((t): [string, React.ReactNode][] => {
              const suffix = totals.length > 1 ? ` (${t.currency})` : "";
              const money = (amount: string) => <Money amount={amount} currency={t.currency} />;
              return [
                [`Outstanding${suffix}`, money(t.outstanding)],
                [`Overdue${suffix}`, money(t.overdue)],
                [`Unapplied payments${suffix}`, money(t.unapplied_payments)],
                [`Unapplied credits${suffix}`, money(t.unapplied_credits)],
                [`Over-applied${suffix}`, money(t.over_applied)],
                [`Net receivable${suffix}`, money(t.net)],
              ];
            }),
          ]}
        />
      </Panel>
      <Panel title="Outstanding by age" flush>
        {totals.length === 0 && <Empty>No records up to the reporting date.</Empty>}
        {totals.map((t) => (
          <AgingChart key={t.currency} totals={t} customerId={customer.id} />
        ))}
      </Panel>
    </div>
  );
}

function FollowUp(props: { customerId: number }) {
  const { customerId } = props;
  const [form, setForm] = useState<Form>(null);
  const exceptions = useApi<Exceptions>("/exceptions", { customer_id: customerId, active_only: true });
  const tasks = useApi<Task[]>("/tasks", { customer_id: customerId });
  const promises = useApi<PromiseToPay[]>("/promises", { customer_id: customerId });
  const contacts = useApi<Correspondence[]>("/correspondence", { customer_id: customerId });
  const links = { customer_id: customerId };
  const toggle = (name: Form, text: string) => (
    <button
      type="button"
      aria-expanded={form === name}
      onClick={() => setForm(form === name ? null : name)}
    >
      {form === name ? "Close" : text}
    </button>
  );
  return (
    <div className="columns">
      <div className="stack">
        <Panel title="Open exceptions" flush>
          <Loaded query={exceptions}>
            {(data) => <ExceptionTable brief rows={data.rows} empty="No open exceptions." />}
          </Loaded>
        </Panel>
        <Panel title="Tasks" flush aside={toggle("task", "New task")}>
          {form === "task" && (
            <div className="panel-body">
              <NewTaskForm links={links} onDone={() => setForm(null)} />
            </div>
          )}
          <Loaded query={tasks}>
            {(data) => <TaskTable brief rows={data} empty="No tasks for this customer." />}
          </Loaded>
        </Panel>
      </div>
      <div className="stack">
        <Panel title="Promises to pay" flush aside={toggle("promise", "Record a promise")}>
          {form === "promise" && (
            <div className="panel-body">
              <PromiseForm links={links} />
            </div>
          )}
          <Loaded query={promises}>{(data) => <PromiseTable items={data} />}</Loaded>
        </Panel>
        <Panel title="Correspondence" flush aside={toggle("contact", "Record contact")}>
          {form === "contact" && (
            <div className="panel-body">
              <CorrespondenceForm links={links} />
            </div>
          )}
          <Loaded query={contacts}>{(data) => <CorrespondenceList items={data} />}</Loaded>
        </Panel>
      </div>
    </div>
  );
}
