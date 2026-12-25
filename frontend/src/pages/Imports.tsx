import { type FormEvent, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import type {
  ImportBatch,
  ImportRows,
  ImportTemplate,
  Issue,
  RecordType,
  SourceRow,
} from "../api/types";
import { CorrectionReview } from "../components/corrections";
import { DataTable } from "../components/DataTable";
import { Options } from "../components/forms";
import { Badge, ErrorText, Field, Loaded, Page, Panel, recordPath } from "../components/ui";
import { formatDateTime, label, plural } from "../lib/format";
import { useApi, useSend } from "../lib/workspace";

export const DATE_FORMATS = ["YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY"];
export const DATE_NAMES = {
  "YYYY-MM-DD": "2026-12-31",
  "MM/DD/YYYY": "12/31/2026 (month first)",
  "DD/MM/YYYY": "31/12/2026 (day first)",
};

export function ImportsPage() {
  const history = useApi<ImportBatch[]>("/imports");
  return (
    <Page
      title="Imports"
      subtitle="Upload CSV files. You see a preview first, and nothing is imported until you confirm it."
    >
      <div className="columns columns-main">
        <Panel title="Import history" flush>
          <Loaded query={history}>
            {(batches) => (
              <DataTable
                caption="Import history"
                rows={batches}
                rowKey={(b) => b.id}
                empty="Nothing has been uploaded yet."
                columns={[
                  {
                    key: "file",
                    header: "File",
                    render: (b) => <Link to={`/imports/${b.id}`}>{b.filename}</Link>,
                    sort: (b) => b.filename,
                  },
                  {
                    key: "type",
                    header: "Records",
                    render: (b) => label(b.record_type),
                    sort: (b) => b.record_type,
                  },
                  {
                    key: "status",
                    header: "Status",
                    render: (b) => <Badge value={b.status} />,
                    sort: (b) => b.status,
                  },
                  {
                    key: "accepted",
                    header: "Accepted",
                    numeric: true,
                    render: (b) => (
                      <>
                        {b.accepted_rows} of {b.total_rows}
                        {b.corrected_rows > 0 && (
                          <span className="cell-note">{b.corrected_rows} corrected</span>
                        )}
                      </>
                    ),
                    sort: (b) => b.accepted_rows,
                  },
                  {
                    key: "problems",
                    header: "Not importable",
                    numeric: true,
                    render: (b) => b.rejected_rows + b.conflict_rows,
                    sort: (b) => b.rejected_rows + b.conflict_rows,
                  },
                  {
                    key: "when",
                    header: "Uploaded",
                    render: (b) => (
                      <>
                        <span className="nowrap">{formatDateTime(b.created_at)}</span>
                        <span className="cell-note">{b.created_by}</span>
                      </>
                    ),
                    sort: (b) => b.id,
                  },
                ]}
              />
            )}
          </Loaded>
        </Panel>
        <Upload />
      </div>
    </Page>
  );
}

function Upload() {
  const navigate = useNavigate();
  const templates = useApi<ImportTemplate[]>("/import-templates");
  const [type, setType] = useState<RecordType>("customers");
  const upload = useSend<ImportBatch>((batch) => navigate(`/imports/${batch.id}`));
  const template = templates.data?.find((t) => t.record_type === type);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!upload.isPending) {
      upload.mutate({ path: "/imports", body: new FormData(event.currentTarget) });
    }
  };
  return (
    <Panel title="Upload a file">
      <form className="form" onSubmit={submit}>
        <Field label="Records in the file">
          <select
            name="record_type"
            value={type}
            onChange={(e) => setType(e.target.value as RecordType)}
          >
            <Options values={["customers", "invoices", "payments", "credits"]} />
          </select>
        </Field>
        <Field label="How dates are written">
          <select name="date_format">
            <Options values={DATE_FORMATS} names={DATE_NAMES} />
          </select>
        </Field>
        <Field label="CSV file" wide>
          <input name="file" type="file" accept=".csv,text/csv" required />
        </Field>
        <ErrorText error={upload.error} />
        <div className="actions">
          <button type="submit" className="primary" disabled={upload.isPending}>
            {upload.isPending ? "Reading…" : "Upload and preview"}
          </button>
        </div>
      </form>
      {template && (
        <>
          <p className="muted">{template.description}</p>
          <p>
            <a href={`/api/import-templates/${type}/example.csv`} download>
              Download an example file
            </a>
          </p>
          <DataTable
            caption={`Columns for ${type}`}
            rows={template.columns}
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
        </>
      )}
    </Panel>
  );
}

const TONE: Record<string, string> = { error: "notice-error", warning: "notice-warning", info: "" };

export function ImportPage() {
  const { id } = useParams();
  const query = useApi<ImportBatch>(`/imports/${id}`);
  return (
    <Loaded query={query}>
      {(batch) => (
        <Page
          title={batch.filename}
          subtitle={`${label(batch.record_type)}, uploaded by ${batch.created_by} on ${formatDateTime(batch.created_at)}`}
        >
          <Decision batch={batch} />
          {batch.notices.map((notice) => (
            <p key={notice.code} className={`notice ${TONE[notice.severity]}`}>
              {notice.message}
            </p>
          ))}
          {batch.status !== "discarded" && batch.conflict_rows > 0 && (
            <CorrectionReview batch={batch} />
          )}
          {batch.status === "previewed" && <Mapping key={batch.date_format} batch={batch} />}
          <Rows batch={batch} />
        </Page>
      )}
    </Loaded>
  );
}

function Decision(props: { batch: ImportBatch }) {
  const { batch } = props;
  const send = useSend<ImportBatch>();
  const path = `/imports/${batch.id}`;
  const counts: [string, number, string][] = [
    ["Rows", batch.total_rows, "in the file"],
    [
      batch.status === "committed" ? "Imported" : "Ready to import",
      batch.accepted_rows,
      `${batch.warning_rows} with warnings`,
    ],
    ["Already imported", batch.already_imported_rows, "skipped"],
    ["Conflicts", batch.conflict_rows, "differ from stored records"],
    ["Rejected", batch.rejected_rows, "have errors"],
  ];
  if (batch.corrected_rows > 0) {
    counts.splice(2, 0, ["Corrected", batch.corrected_rows, "changed a stored record"]);
  }
  return (
    <>
      <div className="stats">
        {counts.map(([name, count, note]) => (
          <div className="stat" key={name}>
            <span className="stat-label">{name}</span>
            <span className="stat-value">{count}</span>
            <span className="stat-note">{note}</span>
          </div>
        ))}
      </div>
      <ErrorText error={send.error} />
      {batch.status === "previewed" && (
        <div className="notice">
          <span>
            {batch.is_duplicate
              ? "There is nothing to import."
              : batch.accepted_rows === 0
                ? "This file has no new row to import."
                : `This is a preview. Confirming imports ${plural(batch.accepted_rows, "row")} and leaves ${batch.total_rows - batch.accepted_rows} out.`}
            {!batch.is_duplicate &&
              batch.conflict_rows > 0 &&
              " Rows that differ from stored records are left out, unless you accept them as corrections below."}
          </span>
          <span className="actions">
            <button
              type="button"
              disabled={send.isPending}
              onClick={() => send.mutate({ path: `${path}/discard` })}
            >
              Discard
            </button>
            <button
              type="button"
              className="primary"
              disabled={send.isPending || batch.is_duplicate || batch.accepted_rows === 0}
              onClick={() => send.mutate({ path: `${path}/commit` })}
            >
              {send.isPending ? "Working…" : `Import ${plural(batch.accepted_rows, "row")}`}
            </button>
          </span>
        </div>
      )}
      {batch.status === "committed" && (
        <p className="notice notice-good">
          <span>
            Imported by {batch.committed_by} on {formatDateTime(batch.committed_at)}. The records
            were checked for exceptions.
          </span>
          <Link to="/exceptions">Review exceptions</Link>
        </p>
      )}
      {batch.status === "discarded" && (
        <p className="notice">This preview was discarded. Nothing was imported from it.</p>
      )}
    </>
  );
}

function Mapping(props: { batch: ImportBatch }) {
  const { batch } = props;
  const templates = useApi<ImportTemplate[]>("/import-templates");
  const send = useSend<ImportBatch>();
  const template = templates.data?.find((t) => t.record_type === batch.record_type);
  const change = (mapping: Record<string, string | null>, dateFormat: string) =>
    send.mutate({
      method: "PUT",
      path: `/imports/${batch.id}/mapping`,
      body: { mapping, date_format: dateFormat },
    });
  return (
    <Panel title="Columns" aside="Changing a choice updates the preview">
      <div className="form">
        <Field label="How dates are written">
          <select
            value={batch.date_format}
            disabled={send.isPending}
            onChange={(e) => change(batch.mapping, e.target.value)}
          >
            <Options values={DATE_FORMATS} names={DATE_NAMES} />
          </select>
        </Field>
        {template?.columns.map((column) => (
          <Field key={column.name} label={`${column.label}${column.required ? " (required)" : ""}`}>
            <select
              value={batch.mapping[column.name] ?? ""}
              disabled={send.isPending}
              onChange={(e) =>
                change({ ...batch.mapping, [column.name]: e.target.value || null }, batch.date_format)
              }
            >
              <option value="">Not in the file</option>
              {batch.headers.map((header) => (
                <option key={header}>{header}</option>
              ))}
            </select>
          </Field>
        ))}
      </div>
      <ErrorText error={send.error} />
    </Panel>
  );
}

const PAGE = 100;

function Rows(props: { batch: ImportBatch }) {
  const { batch } = props;
  const [show, setShow] = useState("");
  const [offset, setOffset] = useState(0);
  const query = useApi<ImportRows>(`/imports/${batch.id}/rows`, {
    status: show === "issues" ? "" : show,
    with_issues: show === "issues",
    limit: PAGE,
    offset,
  });
  return (
    <Panel title="Rows" flush aside={query.data && plural(query.data.total, "row")}>
      <div className="panel-body filters">
        <Field label="Show">
          <select
            value={show}
            onChange={(e) => {
              setShow(e.target.value);
              setOffset(0);
            }}
          >
            <option value="">All rows</option>
            <option value="issues">Rows with errors or warnings</option>
            <Options values={["accepted", "corrected", "conflict", "rejected", "already_imported"]} />
          </select>
        </Field>
      </div>
      <Loaded query={query}>
        {(data) => (
          <>
            <DataTable<SourceRow>
              caption="Rows of the file"
              rows={data.rows}
              rowKey={(r) => r.id}
              empty="No rows match."
              columns={[
                { key: "n", header: "Row", numeric: true, render: (r) => r.row_number },
                {
                  key: "status",
                  header: "Result",
                  render: (r) => (
                    <>
                      <Badge value={r.status} />
                      {r.entity_id && r.entity_type && (
                        <span className="cell-note">
                          <Link to={recordPath({ type: r.entity_type, id: r.entity_id })}>
                            Open {r.entity_type}
                          </Link>
                        </span>
                      )}
                    </>
                  ),
                },
                {
                  key: "issues",
                  header: "Errors and warnings",
                  render: (r) => <Issues issues={r.issues} />,
                },
                ...batch.headers.map((header) => ({
                  key: `raw-${header}`,
                  header,
                  render: (r: SourceRow) => r.raw[header] ?? "",
                })),
              ]}
            />
            {data.total > PAGE && (
              <div className="panel-body actions">
                <button type="button" disabled={offset === 0} onClick={() => setOffset(offset - PAGE)}>
                  Previous
                </button>
                <span className="muted">
                  {offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}
                </span>
                <button
                  type="button"
                  disabled={offset + PAGE >= data.total}
                  onClick={() => setOffset(offset + PAGE)}
                >
                  Next
                </button>
              </div>
            )}
          </>
        )}
      </Loaded>
    </Panel>
  );
}

function Issues(props: { issues: Issue[] }) {
  if (props.issues.length === 0) return <span className="muted">None</span>;
  return (
    <ul>
      {props.issues.map((issue) => (
        <li key={`${issue.code}-${issue.field}`}>
          {issue.severity === "warning" && "Warning: "}
          {issue.message}
        </li>
      ))}
    </ul>
  );
}
