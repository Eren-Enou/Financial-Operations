# Architecture

One backend process, one database and one browser application, for one developer to understand and
run on a laptop.

```
Browser: React, TypeScript        frontend/src
   |  JSON; types generated from the API description
FastAPI                           backend/app/main.py
   |
   +-- identity      users, organizations, memberships, the request's context
   +-- records       customers, invoices, payments, credits, applications, source rows
   +-- imports       CSV reading, mapping, checking, preview, confirmation, corrections
   +-- receivables   the ledger: balances and aging for a reporting date
   +-- exceptions    rules, detection runs, investigation, comparison of two checks
   +-- reconciliation  aging reports of another system, compared with the ledger
   +-- workflow      tasks, notes, correspondence, promises to pay
   +-- audit         append-only log of changes
   +-- dashboard     combines the others, calculates nothing itself
   |
SQLAlchemy, Alembic
   |
SQLite, in WAL mode               backend/data/finops.db
```

A module has `models.py` (tables), `service.py` (behavior) and `api.py` (endpoints), as far as it
needs them.

## Decisions

**Calculation is separate from storage.** `receivables/ledger.py` and `exceptions/rules.py` are pure
functions over plain values. They read no database and no clock, so they are tested directly,
including with generated data. `receivables/loading.py` turns stored records into those values.

**Balances are calculated, never stored.** There is no second copy that could disagree with the
records. The cost is that each request reads the organization's ledger. See "Performance".

**Imports have two steps.** A preview stores the original rows and what is wrong with them. The
confirmation makes the same plan again, refuses if it differs, and stores the records, the audit
entry and the resulting exceptions in one transaction.

**A record keeps its identity through corrections.** An accepted correction updates the row in place
and stores a `RecordCorrection` with the values before and after. The alternative, a new row per
version, would make every balance query choose the right version, and one forgotten filter would
count a record twice. The write guard in `app/db.py` lets a record change only when such a correction
is saved in the same flush. Replaced applications are retired, not deleted.

**Checks keep what they found.** Each run stores its findings, totals and a small note of how far the
records had come. `receivables/history.py` rebuilds the records of that moment from the note, which
is what separates new information from the passage of time.

**Reconciliation has its own tables.** An imported report can never turn into an accounting record.

**Exceptions are the shared queue.** A finding has a fingerprint that names the problem, so that
later runs recognize it. New domains such as payables should add records and rules, and reuse
the exceptions, tasks and audit modules as they are.

## Keeping organizations apart

Every table with customer data inherits `OrgScoped` (`app/db.py`). Four layers protect it:

1. Each ORM query automatically gets a filter on the request's organization.
2. Each loaded row is checked again. A row of another organization raises an error.
3. Each saved row must belong to the request's organization.
4. Foreign keys between such tables include the organization, so the database itself refuses a
   link across organizations.

Layer 1 once failed silently during development, because `with_loader_criteria` was called on a
mixin without `include_aliases=True`. Layer 2 exists for that reason, and `tests/test_isolation.py`
covers each kind of query. Raw SQL gets no filter, so don't use it for customer data.

## Security, and what is missing

In place: the server listens on 127.0.0.1 and refuses other clients and unknown host names; it
refuses to start outside development and test mode; uploads are limited in size and rows; the log
leaves out query strings and never contains file contents; the application sends no data to third
parties.

Missing:

| Area | What is needed |
|---|---|
| Authentication | Real sign-in and sessions. `identity/context.py` (`get_context`) is the only place that decides who the user is. It trusts the `X-Dev-User-Id` header today |
| Authorization | Rules per role, enforced in the services. The roles are stored but not used |
| Encryption | TLS in front of the application, an encrypted disk or database, and managed keys |
| Backups | Scheduled, encrypted and off the machine, with a restore that has been tried |
| Deployment | A production server and settings, PostgreSQL, secret storage, monitoring, rate limits |

## Technology

| Choice | Reason |
|---|---|
| Python 3.12, FastAPI, Pydantic | Exact integers and decimals, and an API description that produces the frontend's types |
| SQLAlchemy, Alembic | Organization filters in one place, and versioned migrations |
| SQLite now, PostgreSQL later | Nothing to install. The path to PostgreSQL is prepared but untested |
| React, TypeScript, Vite, TanStack Query | Common tools that another developer can take over |
| uv, npm | Lock files for repeatable installs |

TypeScript stays on version 5, because `openapi-typescript` 7.13 doesn't work with version 7.

### Rattle was considered first and rejected

The specification preferred the Rattle language if it was mature enough. It was evaluated on
2026-12-24 from its documentation. Nothing was installed or run.

- The [official repository](https://github.com/anthropics/rattle) calls it an unmaintained research
  preview, and asks people not to use it in production.
- It runs on x86-64 Linux only and has no ready-made builds. Building it takes hours on a large
  Linux machine. Development happens on Windows, without WSL or Docker.
- Its standard library lists no web server, SQL driver or decimal type, and there is no package
  registry.
- A [community fork](https://github.com/rattle-foundation/rattle) from 22 December 2026 offers
  unsigned Windows previews and some of these parts, and says itself that it is unaudited and not
  ready for production.

Financial records need proven storage and arithmetic, so the specification's fallback was used. It
is worth another look when there is a maintained release with a database driver.

## Performance

Measured once, on 2026-12-24, on the development machine (24 logical processors, 32 GB) with
SQLite, for an organization with 500 customers, 10,000 invoices and 9,000 payments:

| Action | Time |
|---|---:|
| Import 10,000 invoices: preview, confirm and check for exceptions | 9 s |
| Import 9,000 payments | 8 s |
| Dashboard, invoice list, customer balances, exceptions | 0.5 to 1.1 s each |

Measured again on 2026-12-25 with the same amounts of data:

| Action | Time |
|---|---:|
| Confirm an import of 10,000 invoices | 7 s |
| Accept 200 corrections | 3 s |
| What changed since the last review | 0.4 s |
| Compare a report of 500 customers | 1 s |

Every check stores its findings, so the database grows with each import.

Demo-sized data answers in milliseconds. The time grows with the number of records, because each
request reads the whole ledger. Beyond this size, first load only the open positions, or cache the
ledger until the next import. Imports would then need to run in the background.
