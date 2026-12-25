# Product vision

**Financial exception management software for small businesses and accounting professionals.**

Identify discrepancies, monitor financial changes, prioritize outstanding issues and manage
their resolution, without replacing your existing accounting software.

## The three questions

Every part of the product should help to answer at least one of these:

1. **What is wrong with my financial records?**
2. **What requires my attention?**
3. **What has changed since I last checked?**

| Question | What answers it today | What is missing |
|---|---|---|
| What is wrong? | Seven detection rules over imported receivables, each with an explanation and the records behind it | Payables, bank and general ledger data; rules that users can configure |
| What requires attention? | Severity, amounts, assigned tasks with due dates, promises to pay | One ranked worklist across exceptions, tasks and promises |
| What has changed? | Import history, detection runs that count new, continuing and cleared exceptions, exception history, audit log | A "since your last visit" view, and comparisons between two reporting dates |

The third question has the weakest answer today. The data for it is already recorded, so it needs
a view rather than new foundations.

## Who it is for

- **Bookkeepers and accounting firms** who look after several client companies. One user can belong
  to many organizations for this reason.
- **Small businesses** with an owner, office manager or controller who does the accounting.

The planned price is $20 to $50 per month. Nothing in the application handles billing yet.

## What it is not

- It doesn't replace accounting software. That stays the book of record, and corrections are made
  there.
- It doesn't correct, merge or delete financial records. It finds problems, and people decide.
- It doesn't use a language model for arithmetic or accounting decisions.

## How the domains fit

Financial exception management is the product. The accounting domains supply the records it
examines and the context to resolve what it finds.

```
        Receivables    Payables    Bookkeeping    Month-end close
              \            |            |              /
               v           v            v             v
     Import with provenance -> Detection rules -> Exceptions
                                                      |
                                Tasks, correspondence, promises, resolution
                                                      |
                                       What changed since last time
```

So a new domain should arrive as imported records plus rules that raise exceptions into the same
queue, not as a separate application with its own list of problems.

## Module roadmap

| Module | State |
|---|---|
| **Financial exception management**: rules, investigation, resolution history | First version built, for receivables |
| **Accounts receivable**: aging, customer balances, payment history, promises to pay | First version built. Deductions, disputes and payment behavior are not |
| **Follow-up work**: tasks, notes, correspondence records | First version built |
| **Accounts payable**: vendor statements, missing and duplicate bills, unapplied vendor credits | Not started |
| **Bookkeeping checks**: missing recurring transactions, unusual amounts | Not started |
| **Month-end close**: checklists, reconciliations, evidence, sign-off | Not started |
| **Financial intelligence**: trends, period comparison, cash flow scenarios | Not started |
