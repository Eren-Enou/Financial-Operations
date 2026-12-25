# Known issues and limits

## Must be solved before real use

| Area | State |
|---|---|
| Authentication | None. The browser names the user, and the API believes it. It is replaced by one function, `get_context` in `identity/context.py` |
| Authorization | Roles exist and are shown, but don't restrict anything. Every member can do everything in their organization |
| Encryption | None at rest: the SQLite file is readable by anyone with access to the disk. No TLS, as only this computer can connect |
| Backups | None, and no restore procedure |
| Deployment | None on purpose. The app refuses to start outside development and test mode |
| Privacy | No retention rules, data export or deletion for an organization |

## Financial correctness

- **Incomplete history overstates balances.** Balances are built from the documents, so a missing
  payment leaves its invoice open. Reconcile with the accounting system's aging report after each
  import. The application doesn't remind anyone to do so.
- **Nothing here was tried with a real export.** Column names, sign conventions and balance
  definitions of real accounting systems are assumptions until then.
- **Some source changes can't be followed**: a new invoice number, a deletion, a change of currency
  or of customer details. [FINANCIAL_RULES.md](FINANCIAL_RULES.md) lists each case.
- **Past reports are restated.** A correction or back-dated import changes the balances of earlier
  dates, and there is no "as it was known then" report. No accounting period can be closed.
- A person who chooses the wrong balance meaning for a report gets differences that aren't real. The
  application suggests this only when the other meaning fits exactly.
- A voided row must state the original amount. Exports that show voided invoices as zero are rejected
  row by row.
- An explanation such as "this invoice has that amount" can be a coincidence.
- There are no write-offs, deductions, disputes, finance charges, accounting periods or currency
  conversion.
- "Today" is the server's local date, which matters once users are in other time zones.

## Product

- Rule thresholds are constants, not settings.
- Exceptions only change when a check runs. Nothing runs by itself, so findings that depend on the
  date are as old as the last check. A notice says so.
- An exception that appeared and went away between two compared checks isn't in the comparison. Its
  own history has it.
- Checks from before version 0002 of the database can't be compared.
- An aging report must start with its column names. Title lines that some exports put above them have
  to be removed first.
- Differences found by a reconciliation don't become exceptions or tasks.
- One person can upload and accept a correction. There is no second approval.
- The overdue rule produces one exception per invoice, so it dominates the list for a customer base
  that pays late. Grouping by customer may work better.
- Two people who edit the same task overwrite each other without a warning.
- Correspondence is only recorded. The application never sends anything.
- Light theme only. The layout fits a phone, but wide tables scroll sideways.

## Technical

- The upgrade to database version 0002 can't be undone, because that would delete evidence. Copy the
  database file first if it matters.
- Each check and each comparison stores its details, so the database grows. Nothing is cleaned up.

- PostgreSQL is untested. The schema avoids SQLite-only features, but no server was available to try
  it, and the `psycopg` driver isn't installed.
- Imported records and audit entries are protected by the application, not by database triggers.
  Somebody with direct database access can change them.
- Each request loads the organization's whole ledger into memory. With 10,000 invoices, a page takes
  about a second and an import about nine. An import is limited to 20,000 rows.
- There is no automated browser test, because it would need another large dependency. The main flows
  were checked by hand in a browser on 2026-12-24 and 2026-12-25.
- The tests show a deprecation notice about `httpx` from Starlette. It has no effect on results.
