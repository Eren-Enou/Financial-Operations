# Financial rules

How every figure is calculated and every finding decided. The code is in
`backend/app/modules/receivables/ledger.py`, `exceptions/rules.py` and `imports/`. A change to a
rule belongs in the code, its test and this document together.

Nothing here has been reviewed by an accountant. Items marked **(assumption)** are choices made
during development that a product owner or accounting professional should confirm.

## Money

- Amounts are stored as whole minor units (cents) with an ISO currency code. The API sends them as
  decimal text. No calculation uses floating point, and the browser doesn't add amounts up.
- An amount with more decimals than its currency has is rejected, never rounded.
- Totals are kept per currency. Nothing is converted, and currencies are never added together.
- A missing amount shows as "—", not as zero.

## Reporting date

Every balance is calculated for a reporting date, using the dates on the documents:

- An invoice counts if it was issued on or before that date.
- A payment or credit counts if it is dated on or before that date.
- An application to an invoice takes effect on the latest of its applied date, the payment's or
  credit's date, and the invoice's date. So a prepayment is unapplied until its invoice is issued.

Import dates play no part **(assumption)**. Importing a back-dated payment therefore changes the
balances of earlier reporting dates.

## Balances

| Figure | Definition |
|---|---|
| Applied | Payments and credits applied to the invoice that have taken effect |
| Outstanding | Invoice amount − applied, but never below zero |
| Over-applied | What was applied beyond the invoice amount. Shown separately, never netted |
| Unapplied payment or credit | Its amount − what is applied and has taken effect, never below zero |
| Overdue | Outstanding on invoices whose due date is before the reporting date |
| Net receivable | Invoiced − payments − credits |

**Cross-check.** The net receivable is calculated from the source documents and again from the open
positions: outstanding − unapplied payments − unapplied credits − over-applied invoices, corrected
for payments that are applied for more than their amount. The two must be equal. If they ever
differ, the receivables page shows an alarm.

An invoice's original amount is never taken as its outstanding balance. A reference to an invoice
that can't be identified doesn't reduce any invoice; that amount counts as unapplied.

## Aging

Days past due = reporting date − due date.

| Bucket | Days past due |
|---|---|
| Current | 0 or less: an invoice due today isn't overdue |
| 1–30, 31–60, 61–90, over 90 | As named |
| No due date | Unknown. Never assumed to be current or overdue |

- Aging is by due date, not invoice date **(assumption)**.
- Aging is gross: unapplied payments and credits don't reduce a bucket and are shown beside it
  **(assumption)**.
- A missing due date isn't derived from the customer's payment terms **(assumption)**.

## Imports

1. A file is read and checked, and shown as a preview. Only a confirmation stores records.
2. The confirmation checks everything again. If stored records changed since the preview, it is
   refused, so that nobody confirms something they haven't seen.
3. The original text of every row is kept. Imported records can't be changed or deleted by the
   application.

| Situation | Result |
|---|---|
| The same file was imported before | Refused |
| A row equals a stored record | "Already imported", skipped |
| A row has a stored record's identifier but different values | "Conflict", not imported; the stored record stays |
| Two equal rows in one file | Both are imported as separate records, and a rule flags them |
| One row of a payment is invalid | All rows of that payment are rejected, since part of it would give wrong balances |
| A stored payment gets an application to another invoice | The application is added |
| A stored payment's application moved to another invoice | Conflict |
| Currency is blank | The organization's currency is used, with a note on the row |
| Dates such as 03/04/2026 | Read only in the format that the user chose, never guessed |

An invoice reference is linked only when it is certain: one invoice, same customer, same currency.
Otherwise it stays pending with a reason, and is linked if the invoice arrives later. That is
recorded in the audit log.

## Exception rules

**Confirmed** means that the imported records prove the finding. It doesn't mean that the source
data is right. **Potential** means that a person must decide.

| Rule | Finds | Finding | Severity |
|---|---|---|---|
| AR-DUP-INV | Invoices of one customer with the same number (ignoring case, spaces and punctuation), or the same date and amount | Potential | High for the number, medium otherwise |
| AR-DUP-PMT | Payments of one customer for the same amount, with the same reference or at most 3 days apart | Potential | High for the reference, medium otherwise |
| AR-OVERDUE | Outstanding invoices after their due date | Confirmed | By bucket: low, medium, high, critical |
| AR-UNAPPLIED-PMT, AR-UNAPPLIED-CR | Payments and credits that aren't fully applied | Confirmed | Medium if the customer has open invoices, otherwise low |
| AR-MISSING-INFO | Open invoices without a due date, payments without a reference | Confirmed | High for a due date, low for a reference |
| AR-ALLOC | More applied than the payment or credit amount, more applied than the invoice amount, references that can't be matched | Confirmed | Critical for the first, high otherwise |

- The three-day window and the severities are assumptions.
- An amount with an unmatched reference is reported by AR-ALLOC only, not also as unapplied.
- Rules run after each import as of today, and on request for any reporting date.

### Life of an exception

- It is open, under investigation or resolved. Resolving takes an outcome and an explanation.
- Finding it again updates its amount and severity and keeps its status and history. A resolved
  exception isn't reopened, even if the condition is still there **(assumption)**.
- When a check stops finding it, it is marked "no longer detected" and never closed automatically.
- **Needs attention** = still detected and open, or under investigation. An exception that cleared
  before anyone looked at it is listed separately. This matters because importing invoices before
  their payments makes paid invoices look overdue until the payments arrive.
- Neither a rule nor a resolution ever changes an accounting record.
