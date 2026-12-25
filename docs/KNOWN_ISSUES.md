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
  payment leaves its invoice open. Nothing compares the result with the accounting system's own
  aging report yet. Until that exists, compare the totals by hand after each import.
- **Changes at the source aren't followed.** An edited invoice shows up as a conflict, and there is
  no way to accept the new version. So a missing due date can't be filled in by a later import.
- Deleted or voided invoices and reversed payment applications aren't detected.
- A changed payment method, payment reference or invoice memo is ignored on re-import.
- A back-dated import changes the balances of earlier reporting dates. No report is frozen.
- There are no write-offs, deductions, disputes, finance charges, accounting periods or currency
  conversion.
- "Today" is the server's local date, which matters once users are in other time zones.

## Product

- Rule thresholds are constants, not settings.
- Exceptions only change when a check runs. If they are for another date than the balances on
  screen, a notice says so.
- "What has changed since I last checked?" is answered only by counts, histories and the audit log.
- The overdue rule produces one exception per invoice, so it dominates the list for a customer base
  that pays late. Grouping by customer may work better.
- Two people who edit the same task overwrite each other without a warning.
- Correspondence is only recorded. The application never sends anything.
- Light theme only. The layout fits a phone, but wide tables scroll sideways.

## Technical

- PostgreSQL is untested. The schema avoids SQLite-only features, but no server was available to try
  it, and the `psycopg` driver isn't installed.
- Imported records and audit entries are protected by the application, not by database triggers.
  Somebody with direct database access can change them.
- Each request loads the organization's whole ledger into memory. With 10,000 invoices, a page takes
  about a second and an import about nine. An import is limited to 20,000 rows.
- There is no automated browser test. The main flows were checked by hand in a browser on
  2026-12-24.
- The tests show a deprecation notice about `httpx` from Starlette. It has no effect on results.
