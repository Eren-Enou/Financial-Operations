# Development status

Last updated on 2026-12-24, at the end of the first development session.

## Milestones

| Milestone | State | Notes |
|---|---|---|
| A. Foundation | Done, except sign-in | Organizations, users, memberships, audit log, migrations. Identity is development-only |
| B. CSV import | Done | Four record types, preview, mapping, errors per row, duplicate protection, provenance |
| C. Receivables | Done | Balances and aging for any date, per currency, down to the source row |
| D. Exceptions | Done | Seven rules, investigation, outcomes, history |
| E. Tasks | Done | Assignment, notes, correspondence records, promises to pay, resolution |
| F. Dashboard | Done | All figures come from stored records |

## Partial

- **Roles** are stored and shown but restrict nothing.
- **"What has changed since I last checked?"** has counts per check, histories and the audit log,
  but no view of its own.
- **PostgreSQL** is prepared for but was never tried.
- **Conflicts** between a file and stored records are reported, but can't be resolved.

## Checks

| Check | Command | Result on 2026-12-24 |
|---|---|---|
| Backend tests | `uv run pytest` | 135 passed |
| Backend style and types | `uv run ruff check .`, `uv run mypy app` | Clean |
| Frontend tests | `npm test` | 20 passed |
| Frontend types and build | `npm run build` | Clean |
| By hand, in a browser | Import with errors, duplicate file, invoice drill-down, exception to task to resolution, reporting date, switching organization | Worked. Found and fixed: cleared findings counted as open |

The backend tests cover money, balances (including generated data checked against a second, simpler
calculation), imports, every rule, the workflow, organization isolation, migrations and demo data.
The hand-worked balances are in [samples/README.md](../samples/README.md).

## Recommended next milestone

**Trustworthy balances for one real client.** Exceptions are only worth something if the balances
behind them match the accounting system. In this order:

1. Import the accounting system's own aging report and compare it with the calculated balances per
   customer. Raise differences as exceptions.
2. Let a person accept a conflicting row as a new version of a record, keeping the old version.
   Today, corrections made at the source never arrive.
3. Build the "since your last visit" view: new, changed and cleared exceptions, and balances
   compared between two dates.

Sign-in, roles, backups and PostgreSQL must come before any real data, whichever comes first.

## Decisions for the product owner

1. Should a resolved exception reopen when its condition is still there, or has become worse?
2. Should aging show gross balances, or subtract unapplied payments and credits?
3. May a missing due date be derived from the customer's payment terms?
4. Are the severities and the three-day window for duplicate payments right?
5. Should overdue invoices be one exception per customer instead of one per invoice?
6. Which accounting system's export should be supported first?
7. Which license should the code have? It has none now, so others may read it but have no right to
   use it.

Decided on 2026-12-24: this repository stays public. So check every commit for secrets, personal
data and real financial data before pushing it.

## Notes for the next developer

- Read [ARCHITECTURE.md](ARCHITECTURE.md) and [FINANCIAL_RULES.md](FINANCIAL_RULES.md) first.
- A rule for a new domain is a function in `exceptions/rules.py` plus an entry in `RULES`.
- After a change to a model, run `uv run alembic revision --autogenerate -m "..."` in `backend/`. A
  test fails if the models and migrations differ.
- After a change to the API, run `npm run gen:api` in `frontend/`.
- `backend/data/` holds the local database and is never committed.
