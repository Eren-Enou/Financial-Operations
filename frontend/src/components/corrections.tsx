/** Corrections: reviewing what a file would change, and reading back what was changed. */
import { type FormEvent, useState } from "react";
import { Link } from "react-router-dom";
import type {
  Correction,
  CorrectionPreview,
  ImportBatch,
  Proposal,
  SourceRecord,
} from "../api/types";
import { formatDate, formatDateTime, plural } from "../lib/format";
import { useApi, useSend } from "../lib/workspace";
import { DataTable } from "./DataTable";
import { ErrorText, Facts, Field, Loaded, Money, Panel, RecordLink } from "./ui";

export function ChangeList(props: { changes: Correction["changes"] }) {
  return (
    <ul className="changes">
      {props.changes.map((change) => (
        <li key={change.label}>
          <strong>{change.label}:</strong> {change.before ?? "(none)"}{" "}
          <span aria-hidden="true">→</span>
          <span className="visually-hidden">becomes</span> {change.after ?? "(none)"}
        </li>
      ))}
    </ul>
  );
}

/**
 * The rows of a file that disagree with stored records and could be accepted as corrections.
 * Nothing is selected at first: changing a record is always a decision, never a default.
 */
export function CorrectionReview(props: { batch: ImportBatch }) {
  const { batch } = props;
  const path = `/imports/${batch.id}`;
  const query = useApi<Proposal[]>(`${path}/corrections`);
  return (
    <Loaded query={query}>
      {(proposals) =>
        proposals.length > 0 && (
          // A new list, for example after another import, starts with nothing selected.
          <Review
            key={proposals.map((p) => p.digest).join()}
            batch={batch}
            proposals={proposals}
          />
        )
      }
    </Loaded>
  );
}

function Review(props: { batch: ImportBatch; proposals: Proposal[] }) {
  const { batch, proposals } = props;
  const path = `/imports/${batch.id}`;
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const [reason, setReason] = useState("");
  const preview = useSend<CorrectionPreview>();
  const accept = useSend<ImportBatch>();
  const isPreview = batch.status === "previewed";
  const accepted = proposals.filter((p) => chosen.has(p.key));

  const choose = (keys: string[], on: boolean) => {
    setChosen((old) => {
      const next = new Set(old);
      for (const key of keys) {
        if (on) next.add(key);
        else next.delete(key);
      }
      return next;
    });
    preview.reset(); // The effect was of another selection.
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (accept.isPending || !preview.data) return;
    accept.mutate({
      path: isPreview ? `${path}/commit` : `${path}/corrections`,
      body: {
        corrections: accepted.map(({ key, digest }) => ({ key, digest })),
        reason: reason.trim(),
      },
    });
  };
  const everyKey = proposals.map((p) => p.key);
  const all = accepted.length === proposals.length;

  return (
    <Panel
      title="Corrections to review"
      flush
      aside={`${plural(proposals.length, "record")} would change`}
    >
      <div className="panel-body">
        <p className="prose">
          These rows have the ID of a stored record but other values. A stored record only changes
          if you select it here, check the effect and give a reason. Its earlier version stays on
          file. What you don&apos;t select stays as it is.
        </p>
        <label className="check">
          <input
            type="checkbox"
            checked={all}
            onChange={(e) => choose(everyKey, e.target.checked)}
          />
          Select all
        </label>
      </div>
      <DataTable
        caption="Corrections to review"
        rows={proposals}
        rowKey={(p) => p.key}
        empty=""
        columns={[
          {
            key: "choose",
            header: "Accept",
            render: (p) => (
              <input
                type="checkbox"
                aria-label={`Accept the change to ${p.record.type} ${p.record.label}`}
                checked={chosen.has(p.key)}
                onChange={(e) => choose([p.key], e.target.checked)}
              />
            ),
          },
          {
            key: "record",
            header: "Record",
            render: (p) => (
              <>
                <RecordLink record={p.record} withType />
                <span className="cell-note">{p.customer_name}</span>
              </>
            ),
            sort: (p) => p.record.label,
          },
          {
            key: "changes",
            header: "What would change",
            render: (p) => <ChangeList changes={p.changes} />,
          },
          {
            key: "from",
            header: "Affects balances from",
            render: (p) => (p.affects_from ? formatDate(p.affects_from) : "No balance changes"),
            sort: (p) => p.affects_from,
          },
          {
            key: "cautions",
            header: "Check first",
            render: (p) =>
              p.cautions.length === 0 ? (
                <span className="muted">—</span>
              ) : (
                <ul>
                  {p.cautions.map((caution) => (
                    <li key={caution}>{caution}</li>
                  ))}
                </ul>
              ),
          },
          {
            key: "rows",
            header: "Rows",
            numeric: true,
            render: (p) => p.row_numbers.join(", "),
          },
        ]}
      />
      {accepted.length > 0 && (
        <div className="panel-body">
          <ErrorText error={preview.error} />
          {preview.data ? (
            <>
              <Effect preview={preview.data} />
              <form className="form" onSubmit={submit}>
                <Field
                  label="Why is this correct?"
                  hint="Kept with the correction, together with your name."
                  wide
                >
                  <textarea
                    required
                    maxLength={1000}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </Field>
                <ErrorText error={accept.error} />
                <div className="actions">
                  <button
                    type="submit"
                    className="primary"
                    disabled={accept.isPending || !reason.trim()}
                  >
                    {accept.isPending ? "Saving…" : confirmText(accepted.length, batch, isPreview)}
                  </button>
                </div>
              </form>
            </>
          ) : (
            <div className="actions">
              <button
                type="button"
                className="primary"
                disabled={preview.isPending}
                onClick={() =>
                  preview.mutate({
                    path: `${path}/corrections/preview`,
                    body: { keys: accepted.map((p) => p.key) },
                  })
                }
              >
                {preview.isPending
                  ? "Calculating…"
                  : `Show the effect of ${plural(accepted.length, "correction")}`}
              </button>
            </div>
          )}
        </div>
      )}
    </Panel>
  );
}

function confirmText(count: number, batch: ImportBatch, isPreview: boolean): string {
  const corrections = `Accept ${plural(count, "correction")}`;
  return isPreview && batch.accepted_rows > 0
    ? `${corrections} and import ${plural(batch.accepted_rows, "new row")}`
    : corrections;
}

function Effect(props: { preview: CorrectionPreview }) {
  const { preview } = props;
  type Row = CorrectionPreview["effects"][number];
  const pair = (r: Row, name: "outstanding" | "overdue" | "unapplied" | "net") => (
    <>
      <Money amount={r.before?.[name] ?? null} currency={r.currency} />{" "}
      <span aria-hidden="true">→</span>
      <span className="visually-hidden">becomes</span>{" "}
      <Money amount={r.after?.[name] ?? null} currency={r.currency} />
    </>
  );
  return (
    <>
      <h3>Effect on balances as of {formatDate(preview.as_of)}, before new rows are added</h3>
      <DataTable
        caption="Effect of the selected corrections on customer balances"
        rows={preview.effects}
        rowKey={(r) => `${r.customer_id}-${r.currency}`}
        empty="No balance changes on this date. Balances for other dates may."
        columns={[
          { key: "customer", header: "Customer", render: (r) => r.customer_name },
          {
            key: "outstanding",
            header: "Outstanding",
            money: true,
            render: (r) => pair(r, "outstanding"),
          },
          { key: "overdue", header: "Overdue", money: true, render: (r) => pair(r, "overdue") },
          {
            key: "unapplied",
            header: "Unapplied",
            money: true,
            render: (r) => pair(r, "unapplied"),
          },
          { key: "net", header: "Net receivable", money: true, render: (r) => pair(r, "net") },
        ]}
      />
      {preview.references_matched > 0 && (
        <p className="muted">
          {plural(preview.references_matched, "payment or credit line")} without a certain invoice
          so far would be matched to one.
        </p>
      )}
      <p className="muted">
        Reports for past dates also use the corrected values. Stored reconciliations and checks
        keep the figures that they were made with.
      </p>
    </>
  );
}

/** Every accepted correction of one record. Shown only when there is one. */
export function RecordHistory(props: { type: string; id: number; version: number }) {
  const query = useApi<Correction[]>(
    `/records/${props.type}/${props.id}/corrections`,
    {},
    { enabled: props.version > 1 },
  );
  if (props.version <= 1) return null;
  return (
    <Panel title="Corrections" aside={`Version ${props.version} counts`}>
      <Loaded query={query}>
        {(corrections) => (
          <ul className="log">
            {[...corrections].reverse().map((item) => (
              <li key={item.id}>
                <strong>
                  Version {item.from_version} became version {item.to_version}
                </strong>
                <ChangeList changes={item.changes} />
                <p className="prose">Reason: {item.reason}</p>
                <span className="muted">
                  Accepted by {item.accepted_by ?? "someone"}, {formatDateTime(item.accepted_at)},
                  from <Link to={`/imports/${item.import_id}`}>this import</Link>
                </span>
                <EarlierRow id={item.previous_source_record_id} version={item.from_version} />
              </li>
            ))}
          </ul>
        )}
      </Loaded>
    </Panel>
  );
}

function EarlierRow(props: { id: number; version: number }) {
  const [open, setOpen] = useState(false);
  const query = useApi<SourceRecord>(`/source-records/${props.id}`, {}, { enabled: open });
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Original row of version {props.version}</summary>
      {open && <Loaded query={query}>{(source) => <SourceRow source={source} />}</Loaded>}
    </details>
  );
}

export function SourceRow(props: { source: SourceRecord }) {
  const { source } = props;
  return (
    <>
      <p>
        Row {source.row_number} of <Link to={`/imports/${source.batch_id}`}>{source.filename}</Link>
        , imported {formatDateTime(source.imported_at)}. The text below is exactly what the file
        held.
      </p>
      <RawRow raw={source.raw} />
    </>
  );
}

export function RawRow(props: { raw: Record<string, string> }) {
  return (
    <Facts
      items={Object.entries(props.raw).map(([name, value]) => [
        name,
        value === "" ? <span className="muted">(blank)</span> : value,
      ])}
    />
  );
}
