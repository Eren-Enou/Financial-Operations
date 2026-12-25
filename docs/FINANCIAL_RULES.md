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

- A voided or reversed document counts until the day before its void or reversal date. If that is
  the document's own date, it never counted.

Import dates play no part **(assumption)**. Importing a back-dated payment, or accepting a
correction, therefore changes the balances of earlier reporting dates. A report for a past date
always shows what is known now, not what was known then. Stored reconciliations and checks keep the
figures that they were made with.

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
3. The original text of every row is kept. A stored record changes only through an accepted
   correction, and is never deleted.

| Situation | Result |
|---|---|
| The same file was imported before | Refused |
| A row equals a stored record | "Already imported", skipped |
| A row has a stored record's identifier but different values | "Conflict". The stored record stays, unless a person accepts the row as a correction |
| An identifier differs from a stored one only in upper and lower case | Imported as another record, with a warning |
| Two equal rows in one file | Both are imported as separate records, and a rule flags them |
| One row of a payment is invalid | All rows of that payment are rejected, since part of it would give wrong balances |
| A stored payment gets an application to another invoice | The application is added |
| A stored payment's application moved, changed or is missing | Conflict, and can be accepted as a correction |
| Currency is blank | The organization's currency is used, with a note on the row |
| Dates such as 03/04/2026 | Read only in the format that the user chose, never guessed |

An invoice reference is linked only when it is certain: one invoice, same customer, same currency.
Otherwise it stays pending with a reason, and is linked if the invoice arrives later. That is
recorded in the audit log.

## Corrections

A correction always comes from a source file. There is no form to edit a record, because the
accounting system is the book of record.

1. The preview lists what would change, with cautions. Nothing is selected.
2. The person selects changes and sees the effect on each customer's balances. It is calculated by
   really applying the corrections and then rolling back.
3. Accepting takes a reason. If anything differs from what was shown, it is refused.
4. The record keeps its identity and gets the next version. The earlier values, both source rows,
   the reason, the person and the time are stored in the same transaction and can't be changed.

Only the current version counts, for every reporting date.

| Case | Rule |
|---|---|
| Invoice amount, date, due date, memo | Can be corrected. Payments stay applied, so a lower amount can leave the invoice over-applied |
| Void | An invoice or credit with a `void_date`. Money applied to a voided invoice is unapplied from that date |
| Reversed payment | A `reversal_date`. Its invoices are open again from that date |
| Payment or credit amount, date, reference, customer | Can be corrected |
| Moved, changed or removed application | The old line is retired and counts nowhere. The new one is added in the same step |
| The file has no void or reversal column | It says nothing about voids. A stored one stays |
| Values from before an accepted correction | Shown as a conflict with a caution, never applied by itself |
| Number of a voided invoice used again | A new invoice, with a warning. References go to the valid one |

Refused, with the reason on the row:

- a change of currency;
- a change of customer details;
- one of several records with the same number, when it isn't certain which one changed;
- a due date removed only because the file has no such column;
- a changed voided invoice in a file without a void column;
- a payment moved to another customer when the file doesn't say what it is applied to;
- a new date that is later than the stored reversal date.

Not recognized as a correction: an invoice that gets another number, or moves to another customer.
Both are imported as new, the second with a warning. A record deleted at the source leaves no trace
in a file, so it stays until a row with a void date arrives.

## Reconciliation

Compares a customer aging summary from the accounting system with the balances calculated here. It
changes no accounting record.

- The person states the reporting date, the currency and the meaning of the balances: open invoices
  only (compared with outstanding), or net of unapplied payments and credits (compared with the net
  receivable). None of them has a default.
- A file that shows another date or currency on any row is refused as a whole, and so is a date in
  the future.
- Customers are matched by their exact ID. Equal names are pointed out, never matched.
- Difference = report − calculated. The results of all groups add up to the total difference.

| Result | Meaning |
|---|---|
| Matches, Differs | Both sides have a balance |
| Not in the report | A balance other than zero here, and no row. Customers at zero are only counted |
| No open records here | The customer exists, but has nothing in this currency |
| Unknown customer | The ID doesn't exist here |
| Several rows, Can't be read | Not compared. The report's total leaves these rows out, while the calculated total includes the customer. The result is marked as incomplete |

A difference isn't called an error. The application looks for possible explanations: the other
definition of the balance, a date within 7 days on which both agree, a record of exactly that
size, rows that weren't imported, open exceptions, a different age. Ages are compared only for
reports of open invoices aged by due date.

The report is stored byte for byte with each of its rows. A result is stored with the records behind
it and never changes. "Compare again" makes a new one.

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
- Rules run after each import or correction as of today, and on request. A check for another date
  changes no exception. It is stored for comparison only.

### Life of an exception

- It is open, under investigation or resolved. Resolving takes an outcome and an explanation.
- It is recognized by the problem, not by record numbers of this application, so another copy of a
  duplicate continues the same exception.
- Finding it again updates its amount and severity and keeps its status and history.
- A resolved exception stays resolved while the same condition is still there. It opens again, with
  its history, when it comes back after being gone, or when it grows beyond what was decided: a
  larger amount or more records **(assumption)**.
- When a check stops finding it, it is marked "no longer detected" and never closed automatically.
- **Needs attention** = still detected and open, or under investigation. An exception that cleared
  before anyone looked at it is listed separately. This matters because importing invoices before
  their payments makes paid invoices look overdue until the payments arrive.
- Neither a rule nor a resolution ever changes an accounting record.

## What changed

Compares two stored checks. By default, the first is the one that this person last marked as
reviewed, and the second is the latest check as of today.

| Kind | Meaning |
|---|---|
| New | Never found before |
| Came back | Found before, gone at the first check, found again |
| Continuing | Found by both, with or without another amount or severity |
| No longer detected | Found by the first only. It keeps its status until a person resolves it |

**Cause.** The records are rebuilt as they were at the first check and evaluated for the second
check's date. What that alone changes comes from time passing. The rest comes from new or corrected
records. If the rebuilt records don't give the first check's own result, for example because a rule
changed since, the page says that the causes can't be told apart.

Amounts of different exceptions can cover the same money, so they are never added up. The exposure
is shown as balances instead.
