import type { AuditEvent } from "../api/types";
import { DataTable } from "../components/DataTable";
import { Loaded, Page, Panel } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { useApi } from "../lib/workspace";

export function ActivityPage() {
  const query = useApi<AuditEvent[]>("/audit", { limit: 500 });
  return (
    <Page title="Audit log" subtitle="The latest 500 changes. Entries can't be edited or deleted.">
      <Panel title="Events" flush>
        <Loaded query={query}>
          {(events) => (
            <DataTable
              caption="Audit events, newest first"
              rows={events}
              rowKey={(e) => e.id}
              empty="Nothing has happened yet."
              columns={[
                {
                  key: "when",
                  header: "When",
                  render: (e) => <span className="nowrap">{formatDateTime(e.created_at)}</span>,
                  sort: (e) => e.id,
                },
                { key: "who", header: "Who", render: (e) => e.actor ?? "System", sort: (e) => e.actor },
                { key: "what", header: "What", render: (e) => e.summary, sort: (e) => e.summary },
                { key: "action", header: "Action", render: (e) => e.action, sort: (e) => e.action },
              ]}
            />
          )}
        </Loaded>
      </Panel>
    </Page>
  );
}
