import { useQuery } from "@tanstack/react-query";
import { NavLink, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { request } from "./api/client";
import type { DevIdentity } from "./api/types";
import { Empty, Loaded, Page } from "./components/ui";
import { today } from "./lib/format";
import { useWorkspace, WorkspaceProvider } from "./lib/workspace";
import { ActivityPage } from "./pages/Activity";
import { ChangesPage } from "./pages/Changes";
import { CustomerPage } from "./pages/Customer";
import { DashboardPage } from "./pages/Dashboard";
import { ExceptionPage, ExceptionsPage } from "./pages/Exceptions";
import { ImportPage, ImportsPage } from "./pages/Imports";
import { InvoicePage, SettlementPage } from "./pages/Records";
import { ReceivablesPage } from "./pages/Receivables";
import {
  ReconciliationLinePage,
  ReconciliationPage,
  ReconciliationsPage,
} from "./pages/Reconciliation";
import { TaskPage, TasksPage } from "./pages/Tasks";

export function App() {
  const identities = useQuery({
    queryKey: ["dev-identities"],
    queryFn: () => request<DevIdentity[]>(null, "GET", "/dev/identities"),
  });
  return (
    <Loaded query={identities}>
      {(found) =>
        found.length === 0 ? (
          <Empty>
            The database is empty. Run <code>uv run python -m app.cli setup</code> in the backend
            folder, then reload this page.
          </Empty>
        ) : (
          <WorkspaceProvider identities={found}>
            <Shell />
          </WorkspaceProvider>
        )
      }
    </Loaded>
  );
}

function Shell() {
  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <div className="sidebar">
        <p className="brand">Financial Operations Workspace</p>
        <nav aria-label="Main">
          <NavLink to="/" end>
            Dashboard
          </NavLink>
          <NavLink to="/exceptions">Exceptions</NavLink>
          <NavLink to="/changes">What changed</NavLink>
          <NavLink to="/tasks">Tasks</NavLink>
          <h2>Records</h2>
          <NavLink to="/receivables">Receivables</NavLink>
          <NavLink to="/reconciliation">Reconciliation</NavLink>
          <NavLink to="/imports">Imports</NavLink>
          <NavLink to="/activity">Audit log</NavLink>
        </nav>
      </div>
      <div>
        <TopBar />
        <Routes>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/exceptions" element={<ExceptionsPage />} />
          <Route path="/exceptions/:id" element={<ExceptionPage />} />
          <Route path="/changes" element={<ChangesPage />} />
          <Route path="/reconciliation" element={<ReconciliationsPage />} />
          <Route path="/reconciliation/:id" element={<ReconciliationPage />} />
          <Route path="/reconciliation/:id/lines/:lineId" element={<ReconciliationLinePage />} />
          <Route path="/tasks" element={<TasksPage />} />
          <Route path="/tasks/:id" element={<TaskPage />} />
          <Route path="/receivables" element={<Navigate to="/receivables/customers" replace />} />
          <Route path="/receivables/:tab" element={<ReceivablesPage />} />
          <Route path="/customers/:id" element={<CustomerPage />} />
          <Route path="/invoices/:id" element={<InvoicePage />} />
          <Route path="/settlements/:kind/:id" element={<SettlementPage />} />
          <Route path="/imports" element={<ImportsPage />} />
          <Route path="/imports/:id" element={<ImportPage />} />
          <Route path="/activity" element={<ActivityPage />} />
          <Route
            path="*"
            element={
              <Page title="Page not found">
                <Empty>Nothing is at this address. Choose a page from the menu.</Empty>
              </Page>
            }
          />
        </Routes>
      </div>
    </div>
  );
}

function TopBar() {
  const { asOf, setAsOf, current, identities, switchTo } = useWorkspace();
  const navigate = useNavigate();
  return (
    <div className="topbar">
      <label>
        Reporting date
        <input
          type="date"
          value={asOf}
          required
          min="1990-01-01"
          max="2100-12-31"
          onChange={(event) => {
            if (event.target.value && event.target.validity.valid) setAsOf(event.target.value);
          }}
        />
      </label>
      {asOf !== today() && (
        <button type="button" onClick={() => setAsOf(today())}>
          Back to today
        </button>
      )}
      <span className="spacer" />
      <span className="dev-flag">Development build, no sign-in</span>
      <label>
        Working as
        <select
          value={`${current.user_id}:${current.organization.id}`}
          onChange={(event) => {
            const [userId, orgId] = event.target.value.split(":").map(Number);
            if (userId && orgId) {
              switchTo({ userId, orgId });
              navigate("/"); // A record of the previous organization can't stay open.
            }
          }}
        >
          {identities.map((i) => (
            <option
              key={`${i.user_id}:${i.organization.id}`}
              value={`${i.user_id}:${i.organization.id}`}
            >
              {i.user_name}, {i.organization.name}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
