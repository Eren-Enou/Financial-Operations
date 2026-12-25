# Sample files

Synthetic data for trying out an import. Import the files in this order:

1. `customers.csv`
2. `invoices.csv`
3. `payments.csv`
4. `credits.csv`

`invoices-with-errors.csv` shows how rejected rows are reported. Three more files belong to the
steps below: `aging-summary.csv`, `invoices-corrected.csv` and `payments-corrected.csv`.

They use customer IDs such as `C-1001`, which the demo organizations don't have, so import
`customers.csv` first there too.

## Expected balances

Worked out by hand, for the reporting date **2026-12-31**, in an organization that holds only these
files. The tests in `backend/tests` compare the application with every table on this page.

| USD | Amount |
|---|---:|
| Invoiced | 16,096.50 |
| Payments | 4,471.25 |
| Credits | 575.00 |
| **Net receivable** (invoiced − payments − credits) | **11,050.25** |
| Outstanding | 12,395.25 |
| Unapplied payments | 1,270.00 |
| Unapplied credits | 75.00 |

| Outstanding by age | USD |
|---|---:|
| Current | 3,400.00 |
| 1–30 days | 1,340.00 |
| 31–60 days | 675.25 |
| 61–90 days | 3,000.00 |
| Over 90 days | 3,000.00 |
| No due date | 980.00 |

Overdue is the four middle rows, 8,015.25. One invoice is in Canadian dollars, with 1,310.00
outstanding. It is never added to the figures above.

The application refuses to reconcile a date in the future. Before 2026-12-31, put
`FINOPS_TODAY=2026-12-31` in `backend/.env` and restart the backend to follow the next two steps,
and remove it afterwards.

## Expected reconciliation

`aging-summary.csv` stands for the customer aging summary of an accounting system. Import it under
Reconciliation with the reporting date **2026-12-31**, currency **USD**, "open invoices only", aged
by due date.

| Customer | Report | Calculated here | Difference | Result |
|---|---:|---:|---:|---|
| C-1001 | 500.00 | 500.00 | 0.00 | Matches |
| C-1002 | 2,475.25 | 3,075.25 | −600.00 | Differs. The two unapplied payments add up to 600.00 |
| C-1003 | not listed | 6,000.00 | | Not in the report. The same name is there as C-1030 |
| C-1004 | 1,980.00 | 1,980.00 | 0.00 | Matches. 980.00 has another age, because INV-2007 has no due date here |
| C-1005 | 420.00 | 840.00 | −420.00 | Differs. INV-2008 is recorded twice here |
| C-1007 | 260.00 | unknown | | No such customer here |
| C-1030 | 6,000.00 | unknown | | No such customer here |
| **Total** | **11,635.25** | **12,395.25** | **−760.00** | |

## Expected balances after the corrections

`invoices-corrected.csv` lowers INV-2003 from 2,400.00 to 1,800.00, adds the missing due date of
INV-2007, and voids the second copy of INV-2008. `payments-corrected.csv` reverses PMT-3002, a
returned check. Nothing changes until the corrections are accepted. After that, for 2026-12-31:

| USD | Before | Change | After |
|---|---:|---|---:|
| Outstanding | 12,395.25 | −600.00 (INV-2003) −420.00 (voided copy) −420.00 (PMT-3006 now has one INV-2008 to pay) +350.50 (INV-2002 open again) | 11,305.75 |
| Unapplied payments | 1,270.00 | −420.00 (PMT-3006) | 850.00 |
| Unapplied credits | 75.00 | | 75.00 |
| Net receivable | 11,050.25 | −600.00 −420.00 +350.50 | 10,380.75 |

| Outstanding by age | USD |
|---|---:|
| Current | 2,800.00 |
| 1–30 days | 1,830.50 |
| 31–60 days | 675.25 |
| 61–90 days | 3,000.00 |
| Over 90 days | 3,000.00 |
| No due date | 0.00 |

Compared again, C-1002 matches, and C-1001 differs, because the report has PMT-3002 as paid.
