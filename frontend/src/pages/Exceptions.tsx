import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import type { ExceptionDetail, Exceptions, Rule, Task } from "../api/types";
import { NewTaskForm, Options, SendForm } from "../components/forms";
import { ExceptionTable } from "../components/tables";
import {
  Badge,
  Empty,
  ErrorText,
  Facts,
  Field,
  Loaded,
  Money,
  Page,
  Panel,
  RecordLink,
} from "../components/ui";
import { formatDate, formatDateTime, label, plural } from "../lib/format";
import { useApi, useSend } from "../lib/workspace";
import { CheckButton, DateMismatch, LastRun } from "./Dashboard";

export function ExceptionsPage() {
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
  const state = get("state") || "active";
  const rules = useApi<Rule[]>("/exceptions/rules");
  const query = useApi<Exceptions>("/exceptions", {
    active_only: state === "active",
    cleared_only: state === "cleared",
    status: ["active", "cleared", "all"].includes(state) ? "" : state,
    rule_id: get("rule_id"),
    severity: get("severity"),
    classification: get("classification"),
  });
  const rule = rules.data?.find((r) => r.id === get("rule_id"));
  return (
    <Page
      title="Exceptions"
      subtitle={query.data && <LastRun run={query.data.last_run} />}
      actions={<CheckButton last={query.data?.last_run ?? null} />}
    >
      {query.data && <DateMismatch run={query.data.last_run} />}
      <Panel title="Findings" flush aside={query.data && plural(query.data.rows.length, "exception")}>
        <div className="panel-body">
          <div className="filters">
            <Field label="Status">
              <select value={state} onChange={(e) => set("state", e.target.value)}>
                <Options
                  values={["active", "investigating", "cleared", "resolved", "all"]}
                  names={{ active: "Needs attention", cleared: "No longer detected" }}
                />
              </select>
            </Field>
            <Field label="Rule">
              <select value={get("rule_id")} onChange={(e) => set("rule_id", e.target.value)}>
                <option value="">Any rule</option>
                {rules.data?.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Severity">
              <select value={get("severity")} onChange={(e) => set("severity", e.target.value)}>
                <option value="">Any severity</option>
                <Options values={["critical", "high", "medium", "low"]} />
              </select>
            </Field>
            <Field label="Finding">
              <select
                value={get("classification")}
                onChange={(e) => set("classification", e.target.value)}
              >
                <option value="">Any finding</option>
                <Options
                  values={["confirmed", "potential"]}
                  names={{
                    confirmed: "Confirmed: the records prove it",
                    potential: "Potential: needs a decision",
                  }}
                />
              </select>
            </Field>
          </div>
          {rule && <p className="muted">{rule.description}</p>}
          {state === "cleared" && (
            <p className="muted">
              A later check stopped finding these before anyone looked at them, often because a
              payment arrived after its invoice. They stay on record until someone resolves them.
            </p>
          )}
        </div>
        <Loaded query={query}>
          {(data) => <ExceptionTable rows={data.rows} empty="No exceptions match." />}
        </Loaded>
      </Panel>
    </Page>
  );
}

const EVENTS: Record<string, string> = {
  detected: "Detected",
  reevaluated: "Updated by a later check",
  cleared: "No longer detected",
  returned: "Detected again",
  reopened: "Detected again, and opened again",
  note: "Note",
  task_created: "Task created",
};

export function ExceptionPage() {
  const { id } = useParams();
  const query = useApi<ExceptionDetail>(`/exceptions/${id}`);
  return (
    <Loaded query={query}>
      {(item) => (
        <Page title={item.title} subtitle={`${item.rule_name} (${item.rule_id})`}>
          <div className="columns columns-main">
            <div className="stack">
              <Panel title="What was found">
                {!item.is_current && (
                  <p className="notice notice-warning">
                    The latest check no longer finds this. That doesn&apos;t mean that it was
                    settled. Resolve it once you know why.
                  </p>
                )}
                <p className="prose">{item.explanation}</p>
                <Facts
                  items={[
                    ["Severity", <Badge key="s" value={item.severity} />],
                    ["Status", <Badge key="t" value={item.status} />],
                    [
                      "Finding",
                      item.classification === "confirmed"
                        ? "Confirmed: the records prove it"
                        : "Potential: needs a decision",
                    ],
                    ["Amount", <Money key="a" amount={item.amount} currency={item.currency} />],
                    ["First detected", formatDate(item.first_detected_on)],
                    ["Last detected", formatDate(item.last_detected_on)],
                    ["Came back", item.recurrences ? plural(item.recurrences, "time") : "Never"],
                    [
                      "Customer",
                      item.customer_id ? (
                        <Link key="c" to={`/customers/${item.customer_id}`}>
                          {item.customer_name}
                        </Link>
                      ) : (
                        "—"
                      ),
                    ],
                    ["Outcome", item.outcome ? label(item.outcome) : "Not decided"],
                  ]}
                />
                <h3>Records involved</h3>
                <ul>
                  {item.records.map((record) => (
                    <li key={`${record.type}-${record.id}`}>
                      <RecordLink record={record} withType />
                    </li>
                  ))}
                </ul>
              </Panel>
              <Investigate item={item} />
            </div>
            <div className="stack">
              <LinkedTasks item={item} />
              <Panel title="History">
                <ul className="log">
                  {[...item.events].reverse().map((event) => (
                    <li key={event.id}>
                      <strong>
                        {event.kind === "status_changed" && event.to_status
                          ? `Changed to ${label(event.to_status).toLowerCase()}`
                          : (EVENTS[event.kind] ?? label(event.kind))}
                      </strong>
                      {event.outcome && <span>{label(event.outcome)}</span>}
                      {event.note && <p className="prose">{event.note}</p>}
                      <span className="muted">
                        {event.actor ?? "System"}, {formatDateTime(event.created_at)}
                      </span>
                    </li>
                  ))}
                </ul>
              </Panel>
            </div>
          </div>
        </Page>
      )}
    </Loaded>
  );
}

function Investigate(props: { item: ExceptionDetail }) {
  const { item } = props;
  const send = useSend();
  const path = `/exceptions/${item.id}`;
  const move = (status: string) => send.mutate({ path: `${path}/status`, body: { status } });
  return (
    <>
      {item.status === "resolved" ? (
        <Panel title="Resolved">
          <p>{item.outcome && label(item.outcome)}</p>
          <ErrorText error={send.error} />
          <div className="actions">
            <button type="button" disabled={send.isPending} onClick={() => move("open")}>
              Reopen
            </button>
          </div>
        </Panel>
      ) : (
        <Panel
          title="Resolve"
          aside={
            <button
              type="button"
              disabled={send.isPending}
              onClick={() => move(item.status === "open" ? "investigating" : "open")}
            >
              {item.status === "open" ? "Start investigating" : "Stop investigating"}
            </button>
          }
        >
          <ErrorText error={send.error} />
          <p className="muted">
            This records your decision. It doesn't change any accounting record: make corrections in
            your accounting system.
          </p>
          <SendForm
            submit="Resolve exception"
            path={`${path}/status`}
            toBody={(values) => ({ ...values, status: "resolved" })}
          >
            <Field label="Outcome">
              <select name="outcome" required defaultValue="">
                <option value="" disabled>
                  Choose an outcome
                </option>
                {["discrepancy_corrected", "discrepancy_accepted", "not_a_discrepancy"].map((o) => (
                  <option key={o} value={o}>
                    {label(o)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Explanation" wide>
              <textarea name="note" required maxLength={5000} />
            </Field>
          </SendForm>
        </Panel>
      )}
      <Panel title="Add a note">
        <SendForm submit="Add note" path={`${path}/notes`} toBody={(values) => values}>
          <Field label="Note" wide>
            <textarea name="note" required maxLength={5000} />
          </Field>
        </SendForm>
      </Panel>
    </>
  );
}

const PRIORITY_FOR: Record<string, string> = { critical: "urgent", high: "high", medium: "normal" };

function LinkedTasks(props: { item: ExceptionDetail }) {
  const { item } = props;
  const [adding, setAdding] = useState(false);
  return (
    <Panel
      title="Tasks"
      flush
      aside={
        <button type="button" aria-expanded={adding} onClick={() => setAdding((on) => !on)}>
          {adding ? "Close" : "Create task"}
        </button>
      }
    >
      {adding && (
        <div className="panel-body">
          <NewTaskForm
            title={item.title}
            priority={PRIORITY_FOR[item.severity] ?? "low"}
            links={{ exception_id: item.id }}
            onDone={(_task: Task) => setAdding(false)}
          />
        </div>
      )}
      {item.tasks.length === 0 ? (
        <Empty>No task has been created for this.</Empty>
      ) : (
        <ul className="panel-body">
          {item.tasks.map((task) => (
            <li key={task.id}>
              <Link to={`/tasks/${task.id}`}>{task.title}</Link> <Badge value={task.status} />
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
