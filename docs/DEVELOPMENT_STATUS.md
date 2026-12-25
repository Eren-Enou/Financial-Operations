# Development status

Last updated on 2026-12-25, after the milestone on reliability, reconciliation and change tracking.

## Milestones

| Milestone | State | Notes |
|---|---|---|
| A. Foundation | Done, except sign-in | Organizations, users, memberships, audit log, migrations. Identity is development-only |
| B. CSV import | Done | Four record types, preview, mapping, errors per row, duplicate protection, provenance |
| C. Receivables | Done | Balances and aging for any date, per currency, down to the source row |
| D. Exceptions | Done | Seven rules, investigation, outcomes, history |
| E. Tasks | Done | Assignment, notes, correspondence records, promises to pay, resolution |
| F. Dashboard | Done | All figures come from stored records |
| G. Reconciliation | Done | Aging summary by customer, stated date, currency and meaning, explanations, drill-down |
| H. Reviewed corrections | Done, with documented limits | Versions, voids, reversals, moved applications. Unsafe cases are refused |
| I. Changes since the last review | Done | Per person, with the cause of each change |

## Partial

- **Roles** are stored and shown but restrict nothing.
- **PostgreSQL** is prepared for but was never tried.
- **Browser tests** are done by hand. The page tests run against canned answers.
- **Reconciliation differences** aren't turned into exceptions or tasks.

## Defects fixed in this milestone

The first six were reproduced on the earlier version with real requests. The last was found by
reading the code:

1. An application missing from a re-imported payment was silently "already imported".
2. A payment or customer ID in another letter case was silently a second record.
3. A changed payment reference was silently ignored.
4. A check for a past date emptied the list of what needs attention today.
5. A resolved exception that went away and came back wasn't shown as needing attention.
6. Two rows of one payment with different references were accepted without a word.
7. A third copy of a duplicate started a new exception and lost the earlier decision.

## Checks

| Check | Command | Result on 2026-12-25 |
|---|---|---|
| Backend tests | `uv run pytest` | 212 passed |
| Backend style and types | `uv run ruff check .`, `uv run mypy app` | Clean |
| Frontend tests | `npm test` | 30 passed |
| Frontend types and build | `npm run build` | Clean |
| By hand, in a browser | Changes, reconciliation with a real upload and column choice, line details, correction with effect and reason, comparing again, voided invoice, phone width | Worked. Found and fixed: unclear labels and wording |

The backend tests cover money, balances (including generated data checked against a second, simpler
calculation), imports, corrections, reconciliation, changes and their causes, every rule, the
workflow, organization isolation, upgrades of an older database and demo data. The hand-worked balances are in
[samples/README.md](../samples/README.md).

## Recommended next milestone

**One accounting system, tried by one bookkeeper.** The balances can now be checked, but only
against synthetic files. In this order:

1. Choose one accounting system. Take the layout of its standard exports from its documentation or a
   sample company, and support them as they are: title lines, column names, negative amounts, voids.
2. Let a bookkeeper try the whole monthly cycle with synthetic or sample-company data: import,
   reconcile, correct, review the changes. Note where they stop or misread something.
3. Turn a reconciliation difference into an exception or task, if that session shows the need.

Sign-in, roles, backups and PostgreSQL must come before any real data, whichever comes first.

## Decisions for the product owner

1. A resolved exception now reopens when it returns or grows, but not while it stays the same. Is
   that right, and should growth have a minimum?
2. Should aging show gross balances, or subtract unapplied payments and credits?
3. May a missing due date be derived from the customer's payment terms?
4. Are the severities and the three-day window for duplicate payments right?
5. Should overdue invoices be one exception per customer instead of one per invoice?
6. Which accounting system's export should be supported first?
7. Should a correction need a second person, or only above some amount?
8. Should past reports be frozen once a month is closed? Today they are restated.
9. Which license should the code have? It has none now, so others may read it but have no right to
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
