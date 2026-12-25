import type { UseQueryResult } from "@tanstack/react-query";
import { type ReactNode, useId } from "react";
import { Link } from "react-router-dom";
import type { RecordRef } from "../api/types";
import { formatChange, formatMoney, isZero, label } from "../lib/format";

export function Page(props: {
  title: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <main className="page" id="main" tabIndex={-1}>
      <header className="page-header">
        <div>
          <h1>{props.title}</h1>
          {props.subtitle && <p className="muted">{props.subtitle}</p>}
        </div>
        {props.actions && <div className="actions">{props.actions}</div>}
      </header>
      {props.children}
    </main>
  );
}

export function Panel(props: {
  title: string;
  aside?: ReactNode;
  children: ReactNode;
  flush?: boolean;
}) {
  const id = useId();
  return (
    <section className="panel" aria-labelledby={id}>
      <header className="panel-header">
        <h2 id={id}>{props.title}</h2>
        {props.aside && <div className="panel-aside">{props.aside}</div>}
      </header>
      <div className={props.flush ? undefined : "panel-body"}>{props.children}</div>
    </section>
  );
}

/** Shows the loading, error or loaded state of a query. */
export function Loaded<T>(props: {
  query: UseQueryResult<T>;
  children: (data: T) => ReactNode;
}) {
  const { data, error, refetch, isFetching } = props.query;
  if (data !== undefined) return <>{props.children(data)}</>;
  if (error) {
    return (
      <div className="notice notice-error" role="alert">
        <p>{error.message}</p>
        <button type="button" onClick={() => void refetch()} disabled={isFetching}>
          Try again
        </button>
      </div>
    );
  }
  return (
    <p className="empty" role="status">
      Loading…
    </p>
  );
}

export function Empty(props: { children: ReactNode }) {
  return <p className="empty">{props.children}</p>;
}

export function ErrorText(props: { error: Error | null }) {
  if (!props.error) return null;
  return (
    <p className="notice notice-error" role="alert">
      {props.error.message}
    </p>
  );
}

export function Money(props: { amount: string | null; currency: string | null; dim?: boolean }) {
  if (props.amount === null || props.currency === null) return <span className="muted">—</span>;
  const quiet = props.dim && isZero(props.amount);
  return (
    <span className={quiet ? "money muted" : "money"}>
      {formatMoney(props.amount, props.currency)}
    </span>
  );
}

/** A difference or a change. The sign carries the direction, so color isn't needed. */
export function Change(props: { amount: string | null; currency: string | null }) {
  if (props.amount === null || props.currency === null) return <span className="muted">—</span>;
  return (
    <span className={isZero(props.amount) ? "money muted" : "money"}>
      {formatChange(props.amount, props.currency)}
    </span>
  );
}

const TONES: Record<string, string> = {
  critical: "critical",
  high: "serious",
  medium: "warning",
  urgent: "critical",
  overdue: "serious",
  rejected: "critical",
  conflict: "serious",
  broken: "critical",
  over_applied: "serious",
  partially_paid: "warning",
  investigating: "info",
  in_progress: "info",
  previewed: "info",
  accepted: "good",
  committed: "good",
  resolved: "good",
  kept: "good",
  paid: "good",
  corrected: "good",
  matched: "good",
  usable: "good",
  different: "serious",
  not_in_report: "warning",
  no_records: "warning",
  unknown_customer: "warning",
  duplicate_in_report: "warning",
  unreadable_in_report: "warning",
  duplicate: "warning",
};

/** A state in words. Color only repeats what the text says. */
export function Badge(props: { value: string; children?: ReactNode }) {
  return (
    <span className={`badge badge-${TONES[props.value] ?? "neutral"}`}>
      {props.children ?? label(props.value)}
    </span>
  );
}

export function Field(props: {
  label: string;
  children: ReactNode;
  hint?: string;
  wide?: boolean;
}) {
  return (
    <label className={props.wide ? "field field-wide" : "field"}>
      <span>{props.label}</span>
      {props.children}
      {props.hint && <small>{props.hint}</small>}
    </label>
  );
}

export function Facts(props: { items: [string, ReactNode][] }) {
  return (
    <dl className="facts">
      {props.items.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function recordPath(record: { type: string; id: number }): string {
  switch (record.type) {
    case "customer":
      return `/customers/${record.id}`;
    case "invoice":
      return `/invoices/${record.id}`;
    default:
      return `/settlements/${record.type}/${record.id}`;
  }
}

export function RecordLink(props: { record: RecordRef | null; withType?: boolean }) {
  if (!props.record) return <span className="muted">—</span>;
  return (
    <Link to={recordPath(props.record)}>
      {props.withType && `${label(props.record.type)} `}
      {props.record.label}
    </Link>
  );
}
