# Sample files

Synthetic data for trying out an import. Import the files in this order:

1. `customers.csv`
2. `invoices.csv`
3. `payments.csv`
4. `credits.csv`

`invoices-with-errors.csv` shows how rejected rows are reported.

They use customer IDs such as `C-1001`, which the demo organizations don't have, so import
`customers.csv` first there too.

## Expected balances

Worked out by hand, for the reporting date **2026-12-31**, in an organization that holds only these
files. `backend/tests/test_receivables.py` compares the application with them.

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
