# Financial Operations Workspace

Financial exception management for small businesses and accounting professionals. It finds
discrepancies in accounting records, ranks what needs attention, and tracks each problem until it
is resolved. It works alongside your accounting software and doesn't replace it.

> **Development build. Don't put it on a network or load real financial data into it.** There is no
> sign-in: anyone who can reach the application can choose to be any user. It therefore only starts
> in development mode and only answers requests from the computer it runs on.

## What works today

- **CSV import** of customers, invoices, payments and credits: preview, column mapping, errors per
  row, duplicate file protection, and a link from every record back to its original row.
- **Receivables**: open balances, aging, partial payments, credits and unapplied amounts for any
  reporting date, by customer and invoice, separately for each currency.
- **Exceptions**: seven rules, each finding with an explanation, a severity and the records behind
  it. Confirmed findings are kept apart from potential ones.
- **Reviewed corrections**: a newer file that disagrees with a stored record proposes a change. A
  person sees the effect on balances, gives a reason and accepts it. Every version is kept.
- **Reconciliation**: your accounting system's aging summary next to the calculated balances, per
  customer, with possible explanations and a path down to the source rows.
- **What changed**: new, returned, continuing and no longer detected exceptions since your last
  review, and whether new records or the passage of time caused each change.
- **Follow-up**: tasks, assignment, notes, correspondence records, promises to pay, resolution and
  an audit log.
- **Dashboard** calculated from the stored records.

[docs/DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md) says what is finished, partial or missing.

## Run it

You need [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 by itself) and Node.js 22 or
later. On Windows, this installs everything, creates a demo database and starts both servers:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/dev.ps1
```

Then open <http://127.0.0.1:5173>. The API describes itself at <http://127.0.0.1:8000/api/docs>.

The same by hand, on any system, in two terminals:

```sh
cd backend
uv sync
uv run python -m app.cli setup    # Creates the database. Adds demo data only if it is empty.
uv run python -m app.cli serve
```

```sh
cd frontend
npm ci
npm run dev
```

After `npm run build`, the backend also serves the finished frontend at <http://127.0.0.1:8000>.

All demo data is synthetic. [samples/](samples/README.md) has CSV files to try an import with.
To start over, stop the servers, delete `backend/data/finops.db` and run `setup` again. A database
from an earlier version is upgraded by `setup` and keeps its records, but gets no new demo data, so
start over to see the demo of the newer screens.

## Try it

With fresh demo data, as Dana Whitfield at Harborline Supply Co.:

1. **What changed** compares today with a review from a month ago.
2. **Reconciliation**, then `aging-summary.csv`: six customers need review. Open Dunmore Print Works
   to see the likely cause, an invoice that was entered twice.
3. **Imports**, then `invoices-corrected.csv`: select the void of INV-10990, show its effect, give a
   reason and accept it.
4. Back in the reconciliation, choose "Compare again with current records". Dunmore now matches, and
   the first comparison still shows what it showed.

## Test it

```sh
cd backend
uv run pytest                                    # Runs on 8 processes.
uv run ruff check . && uv run ruff format --check . && uv run mypy app

cd ../frontend
npm test
npm run build                                    # Also checks the types.
```

After a change to the API, run `npm run gen:api` in `frontend/` to update its TypeScript types.

## Settings

The defaults need no configuration. To change one, copy [.env.example](.env.example) to
`backend/.env`, which Git ignores.

## Documentation

| Document | Contents |
|---|---|
| [PRODUCT_VISION.md](docs/PRODUCT_VISION.md) | What the product is, who it is for, and the module roadmap |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Structure, technology choices, organization isolation, security gaps |
| [FINANCIAL_RULES.md](docs/FINANCIAL_RULES.md) | Every calculation, import rule and exception rule |
| [DEVELOPMENT_STATUS.md](docs/DEVELOPMENT_STATUS.md) | Progress, and where to continue |
| [KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md) | Defects, limits and risks |

This software gives no audit assurance and claims no regulatory compliance.
