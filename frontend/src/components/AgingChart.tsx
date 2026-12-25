import { Link } from "react-router-dom";
import type { Totals } from "../api/types";
import { compareAmounts, formatMoney, label, plural, shareOf } from "../lib/format";
import { toQuery } from "../api/client";

/** Outstanding receivables by age. Each row opens the invoices that make up its amount. */
export function AgingChart(props: { totals: Totals; customerId?: number }) {
  const { totals } = props;
  const largest = totals.buckets.reduce(
    (max, b) => (compareAmounts(b.amount, max) > 0 ? b.amount : max),
    "0",
  );
  return (
    <ul className="aging" aria-label={`Outstanding ${totals.currency} by days past due`}>
      {totals.buckets.map((bucket) => {
        const amount = formatMoney(bucket.amount, totals.currency);
        const detail = `${plural(bucket.invoices, "invoice")}, ${shareOf(
          bucket.amount,
          totals.outstanding,
        )}% of outstanding`;
        return (
          <li key={bucket.bucket}>
            <Link
              to={`/receivables/invoices${toQuery({ bucket: bucket.bucket, currency: totals.currency, customer_id: props.customerId })}`}
              aria-label={`${label(bucket.bucket)}: ${amount}, ${detail}`}
            >
              <span className="aging-label">{label(bucket.bucket)}</span>
              <span className="aging-track">
                <span
                  className="aging-bar"
                  style={{ width: `${shareOf(bucket.amount, largest) * 0.7}%` }}
                />
                <span className="aging-value">{amount}</span>
              </span>
              <span className="aging-tip" role="presentation">
                {detail}
              </span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
