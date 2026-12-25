/** What changed since the reader's last review, and whether records or time caused it. */
import type { ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { Changes, Check, Comparison, ItemChange } from "../api/types";
import { ChangeList } from "../components/corrections";
import { type Column, DataTable } from "../components/DataTable";
import { SendForm } from "../components/forms";
import {
  Badge,
  Change,
  Empty,
  Field,
  Loaded,
  Money,
  Page,
  Panel,
  RecordLink,
} from "../components/ui";
import { formatDate, formatDateTime, isZero, label, plural } from "../lib/format";
import { useApi } from "../lib/workspace";
import { CheckButton } from "./Dashboard";

const CAUSE: Record<string, string> = {
  records: "New or corrected records",
  date: "Time passed",
  both: "Records and time",
  unknown: "Can't be told apart",
};

export function ChangesPage() {
  const [params, setParams] = useSearchParams();
  const start = params.get("start") ?? "";
  const end = params.get("end") ?? "";
  const query = useApi<Changes>("/changes", { start, end });
  const checks = useApi<Check[]>("/checks");
  const choose = (name: string, value: string) =>
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        if (value) next.set(name, value);
        else next.delete(name);
        return next;
      },
      { replace: true },
    );
  const own = !start && !end;
  const review = query.data?.checkpoint;
  return (
    <Page
      title="What changed"
      subtitle={
        query.data &&
        (review
          ? `You last reviewed the findings on ${formatDateTime(review.created_at)}, as of ${formatDate(review.as_of)}.${review.note ? ` Your note: ${review.note}` : ""}`
          : "You haven't marked anything as reviewed yet.")
      }
      actions={<CheckButton last={query.data?.latest ?? null} />}
    >
      <div className="filters">
        <Field label="Compare">
          <CheckSelect
            checks={checks.data}
            value={start}
            onChange={(value) => choose("start", value)}
            first="My last review"
          />
        </Field>
        <Field label="With">
          <CheckSelect
            checks={checks.data}
            value={end}
            onChange={(value) => choose("end", value)}
            first="The latest check"
          />
        </Field>
        {!own && (
          <button type="button" onClick={() => setParams({}, { replace: true })}>
            Back to my last review
          </button>
        )}
      </div>
      <Loaded query={query}>
        {(data) => (
          <>
            {data.comparison ? (
              <Result comparison={data.comparison} />
            ) : (
              <Panel title="Nothing to compare yet">
                <p className="prose">
                  {data.latest
                    ? "Look through the exceptions first, then mark them as reviewed. From then on, this page shows what is new, what went away and what got larger or smaller since that moment. You can also choose an earlier check above."
                    : "Import records first. They are checked right away, and this page then has a starting point."}
                </p>
                <p>
                  {data.latest ? (
                    <Link to="/exceptions">Open exceptions</Link>
                  ) : (
                    <Link to="/imports">Import records</Link>
                  )}
                </p>
              </Panel>
            )}
            {own && data.latest && <MarkReviewed latest={data.latest} />}
          </>
        )}
      </Loaded>
    </Page>
  );
}

function CheckSelect(props: {
  checks: Check[] | undefined;
  value: string;
  onChange: (value: string) => void;
  first: string;
}) {
  return (
    <select value={props.value} onChange={(e) => props.onChange(e.target.value)}>
      <option value="">{props.first}</option>
      {props.checks?.map((check) => (
        <option key={check.id} value={check.id} disabled={!check.can_compare}>
          {formatDateTime(check.created_at)}, as of {formatDate(check.as_of)}
          {check.import_filename ? ` (after ${check.import_filename})` : ""}
          {!check.is_live && !check.import_filename ? " (another date)" : ""}
          {check.can_compare ? "" : " (can't be compared)"}
        </option>
      ))}
    </select>
  );
}

function MarkReviewed(props: { latest: Check }) {
  const { latest } = props;
  return (
    <Panel title="Finish your review">
      <p className="muted">
        This sets your starting point to the check of {formatDateTime(latest.created_at)}. It
        resolves nothing: open exceptions stay open. Your colleagues have their own starting point.
      </p>
      <SendForm
        submit="Mark as reviewed"
        path="/review-checkpoints"
        toBody={(values) => ({ run_id: latest.id, note: values.note })}
      >
        <Field label="Note (optional)" wide>
          <input name="note" maxLength={5000} placeholder="For example: month-end review" />
        </Field>
      </SendForm>
    </Panel>
  );
}

/** One sentence that says what can have caused the changes below. */
function reasonText(comparison: Comparison): string {
  const { start, end, date_changed, records_changed, separable } = comparison;
  const dates = `from ${formatDate(start.as_of)} to ${formatDate(end.as_of)}`;
  if (!date_changed && !records_changed) {
    return `Both checks cover the same records as of ${formatDate(end.as_of)}, so the findings are the same.`;
  }
  if (!records_changed) {
    return `The reporting date moved ${dates}. No record was imported or corrected, so everything below comes from time passing.`;
  }
  if (!date_changed) {
    return `Both checks are as of ${formatDate(end.as_of)}. Everything below comes from records that were imported or corrected.`;
  }
  return separable
    ? `The reporting date moved ${dates}, and records were imported or corrected. Each change says which of the two caused it.`
    : `The reporting date moved ${dates}, and records were imported or corrected. The first check can't be reproduced any more, so this page can't say which of the two caused a change.`;
}

const CAUSE_NOTE: Record<string, string> = {
  records: "from records",
  date: "from time passing",
  both: "from both",
  unknown: "with an unknown cause",
};

function causes(items: ItemChange[]): string {
  const count = (cause: string) => items.filter((i) => i.cause === cause).length;
  return (
    Object.keys(CAUSE_NOTE)
      .filter((cause) => count(cause) > 0)
      .map((cause) => `${count(cause)} ${CAUSE_NOTE[cause]}`)
      .join(", ") || "None"
  );
}

function Result(props: { comparison: Comparison }) {
  const { comparison } = props;
  const of = (kind: string) => comparison.items.filter((i) => i.kind === kind);
  const [fresh, returned, gone, continuing] = [
    of("new"),
    of("returned"),
    of("no_longer_detected"),
    of("continuing"),
  ];
  const changed = continuing.filter((i) => i.cause !== null);
  const unchanged = continuing.filter((i) => i.cause === null);
  return (
    <>
      <p className="notice">{reasonText(comparison)}</p>
      <div className="stats">
        {(
          [
            ["New", fresh, causes(fresh)],
            ["Came back", returned, causes(returned)],
            ["Continuing, changed", changed, causes(changed)],
            ["Continuing, unchanged", unchanged, "Same amount and severity"],
            ["No longer detected", gone, "Not the same as resolved"],
          ] as [string, ItemChange[], string][]
        ).map(([name, items, note]) => (
          <div className="stat" key={name}>
            <span className="stat-label">{name}</span>
            <span className="stat-value">{items.length}</span>
            <span className="stat-note">{note}</span>
          </div>
        ))}
      </div>
      <Exposure comparison={comparison} />
      <ItemPanel
        title="New"
        items={fresh}
        columns={[severity, exception, customer, cause, status, after]}
        empty="No exception was found for the first time."
      />
      {returned.length > 0 && (
        <ItemPanel
          title="Came back"
          intro="These were found before, had gone, and are found again. One that was already resolved is open again, with its history."
          items={returned}
          columns={[severity, exception, customer, cause, status, after]}
        />
      )}
      <ItemPanel
        title="Continuing, with another amount or severity"
        items={changed}
        columns={[severity, exception, customer, cause, status, before, after, difference]}
        empty="No continuing exception changed."
      />
      <ItemPanel
        title="No longer detected"
        intro="The rules don't find these any more, for example because a payment arrived or a record was corrected. That doesn't decide anything: each one keeps its status until someone resolves it."
        items={gone}
        columns={[severity, exception, customer, cause, status, before]}
        empty="Everything that was found before is still found."
      />
      {unchanged.length > 0 && (
        <details>
          <summary>{plural(unchanged.length, "continuing exception")} without a change</summary>
          <ItemPanel
            title="Continuing, unchanged"
            items={unchanged}
            columns={[severity, exception, customer, status, after]}
          />
        </details>
      )}
      <div className="columns">
        <NewInformation comparison={comparison} />
        <Decisions comparison={comparison} />
      </div>
    </>
  );
}

function Exposure(props: { comparison: Comparison }) {
  const { start, end } = props.comparison;
  const totals = props.comparison.totals.filter((t) => !isZero(t.before) || !isZero(t.after));
  const several = new Set(totals.map((t) => t.currency)).size > 1;
  return (
    <Panel title="Balances" flush>
      <DataTable
        caption="Balances at both checks, and why they changed"
        rows={totals}
        rowKey={(t) => `${t.currency}-${t.name}`}
        empty="There were no records at either check."
        columns={[
          {
            key: "name",
            header: "Balance",
            render: (t) => `${label(t.name)}${several ? `, ${t.currency}` : ""}`,
          },
          {
            key: "before",
            header: `As of ${formatDate(start.as_of)}`,
            money: true,
            render: (t) => <Money amount={t.before} currency={t.currency} />,
          },
          {
            key: "date",
            header: "Time passed",
            money: true,
            render: (t) => <Change amount={t.due_to_date} currency={t.currency} />,
          },
          {
            key: "records",
            header: "New or corrected records",
            money: true,
            render: (t) => <Change amount={t.due_to_records} currency={t.currency} />,
          },
          {
            key: "after",
            header: `As of ${formatDate(end.as_of)}`,
            money: true,
            render: (t) => <Money amount={t.after} currency={t.currency} />,
          },
          {
            key: "change",
            header: "Change",
            money: true,
            render: (t) => <Change amount={t.change} currency={t.currency} />,
          },
        ]}
      />
    </Panel>
  );
}

const SEVERITY = ["low", "medium", "high", "critical"];

const severity: Column<ItemChange> = {
  key: "severity",
  header: "Severity",
  render: (i) => {
    const now = i.severity_after ?? i.severity_before;
    return (
      <>
        {now && <Badge value={now} />}
        {i.severity_raised && <span className="cell-note">Raised from {i.severity_before}</span>}
        {i.severity_lowered && <span className="cell-note">Lowered from {i.severity_before}</span>}
      </>
    );
  },
  sort: (i) => SEVERITY.indexOf(i.severity_after ?? i.severity_before ?? "low"),
};

const exception: Column<ItemChange> = {
  key: "title",
  header: "Exception",
  render: (i) => (
    <>
      {i.exception_id ? <Link to={`/exceptions/${i.exception_id}`}>{i.title}</Link> : i.title}
      <span className="cell-note">{i.rule_name}</span>
    </>
  ),
  sort: (i) => i.title,
};

const customer: Column<ItemChange> = {
  key: "customer",
  header: "Customer",
  render: (i) =>
    i.customer_id ? <Link to={`/customers/${i.customer_id}`}>{i.customer_name}</Link> : "—",
  sort: (i) => i.customer_name,
};

const cause: Column<ItemChange> = {
  key: "cause",
  header: "Because of",
  render: (i) => (i.cause ? CAUSE[i.cause] : "—"),
  sort: (i) => i.cause,
};

const status: Column<ItemChange> = {
  key: "status",
  header: "Status now",
  render: (i) => (
    <>
      {i.status ? <Badge value={i.status} /> : <span className="muted">Not tracked</span>}
      {i.was_reopened && <span className="cell-note">Opened again</span>}
    </>
  ),
  sort: (i) => i.status,
};

const before: Column<ItemChange> = {
  key: "before",
  header: "Amount before",
  money: true,
  render: (i) => <Money amount={i.amount_before} currency={i.currency} />,
  sort: (i) => i.amount_before,
};

const after: Column<ItemChange> = {
  key: "after",
  header: "Amount now",
  money: true,
  render: (i) => <Money amount={i.amount_after} currency={i.currency} />,
  sort: (i) => i.amount_after,
};

const difference: Column<ItemChange> = {
  key: "difference",
  header: "Change",
  money: true,
  render: (i) => <Change amount={i.amount_change} currency={i.currency} />,
  sort: (i) => (i.amount_change && !isZero(i.amount_change) ? i.amount_change : null),
};

function ItemPanel(props: {
  title: string;
  intro?: string;
  items: ItemChange[];
  columns: Column<ItemChange>[];
  empty?: ReactNode;
}) {
  return (
    <Panel title={props.title} flush aside={plural(props.items.length, "exception")}>
      {props.intro && props.items.length > 0 && <p className="panel-body muted">{props.intro}</p>}
      <DataTable
        caption={`${props.title}: list of exceptions`}
        rows={props.items}
        rowKey={(i) => `${i.rule_id}-${i.exception_id}-${i.title}`}
        empty={props.empty}
        columns={props.columns}
      />
    </Panel>
  );
}

function NewInformation(props: { comparison: Comparison }) {
  const { imports, corrections } = props.comparison;
  return (
    <Panel title="Imported and corrected in between">
      {imports.length === 0 && <p className="muted">No records were imported or corrected.</p>}
      {imports.length > 0 && (
        <ul className="log">
          {imports.map((item) => (
            <li key={item.id}>
              <Link to={`/imports/${item.id}`}>{item.filename}</Link>
              <span className="muted">
                {label(item.record_type)}: {item.added_rows} added, {item.corrected_rows} corrected
                {item.conflict_rows > 0 && `, ${item.conflict_rows} left as conflicts`}.{" "}
                {formatDateTime(item.committed_at)}
              </span>
            </li>
          ))}
        </ul>
      )}
      {corrections.length > 0 && (
        <>
          <h3>Accepted corrections</h3>
          <ul className="log">
            {corrections.map((item) => (
              <li key={item.id}>
                <RecordLink record={item.record} withType />
                <ChangeList changes={item.changes} />
                <span className="muted">
                  {item.accepted_by}, {formatDateTime(item.accepted_at)}: {item.reason}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </Panel>
  );
}

function Decisions(props: { comparison: Comparison }) {
  const { decisions } = props.comparison;
  return (
    <Panel title="Decisions in between">
      {decisions.length === 0 ? (
        <Empty>Nobody changed the status of an exception.</Empty>
      ) : (
        <ul className="log">
          {decisions.map((item) => (
            <li key={`${item.exception_id}-${item.created_at}`}>
              <Link to={`/exceptions/${item.exception_id}`}>{item.title}</Link>
              <span>
                {item.to_status && `Changed to ${label(item.to_status).toLowerCase()}`}
                {item.outcome && `: ${label(item.outcome).toLowerCase()}`}
              </span>
              {item.note && <p className="prose">{item.note}</p>}
              <span className="muted">
                {item.actor ?? "System"}, {formatDateTime(item.created_at)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
