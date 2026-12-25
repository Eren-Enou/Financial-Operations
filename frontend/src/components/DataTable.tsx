import { type ReactNode, useMemo, useState } from "react";
import { compareAmounts } from "../lib/format";
import { Empty } from "./ui";

export interface Column<Row> {
  key: string;
  header: string;
  render: (row: Row) => ReactNode;
  /** What to sort by. Leave it out to make the column unsortable. */
  sort?: (row: Row) => string | number | null;
  /** How to compare: money is exact decimal text, not a word. */
  numeric?: boolean;
  money?: boolean;
  footer?: ReactNode;
}

export interface Sort {
  key: string;
  descending: boolean;
}

/** Orders rows by a column, with missing values last in either direction. */
export function sortRows<Row>(rows: Row[], column: Column<Row>, descending: boolean): Row[] {
  const get = column.sort;
  if (!get) return rows;
  const compare = (a: string | number, b: string | number): number => {
    if (column.money) return compareAmounts(String(a), String(b));
    if (typeof a === "number" && typeof b === "number") return a - b;
    return String(a).localeCompare(String(b), "en", { numeric: true, sensitivity: "base" });
  };
  return [...rows].sort((a, b) => {
    const x = get(a);
    const y = get(b);
    if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
    return descending ? compare(y, x) : compare(x, y);
  });
}

export function DataTable<Row>(props: {
  caption: string;
  columns: Column<Row>[];
  rows: Row[];
  rowKey: (row: Row) => string | number;
  empty: ReactNode;
  initialSort?: Sort;
  /** Set both when the server sorts, because this page holds only some of the rows. */
  sort?: Sort;
  onSort?: (sort: Sort) => void;
}) {
  const { columns, rows, onSort } = props;
  const [ownSort, setOwnSort] = useState<Sort | undefined>(props.initialSort);
  const sort = props.sort ?? ownSort;

  const shown = useMemo(() => {
    const column = columns.find((c) => c.key === sort?.key);
    return onSort || !sort || !column ? rows : sortRows(rows, column, sort.descending);
  }, [columns, rows, sort, onSort]);

  if (rows.length === 0) return <Empty>{props.empty}</Empty>;
  const alignment = (c: Column<Row>) => (c.numeric || c.money ? "number" : undefined);

  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label={props.caption}>
      <table>
        <caption className="visually-hidden">{props.caption}</caption>
        <thead>
          <tr>
            {columns.map((column) => {
              const active = sort?.key === column.key;
              const direction = sort?.descending ? "descending" : "ascending";
              return (
                <th
                  key={column.key}
                  scope="col"
                  className={alignment(column)}
                  aria-sort={active ? direction : undefined}
                >
                  {column.sort ? (
                    <button
                      type="button"
                      className="sort"
                      onClick={() => {
                        const next = {
                          key: column.key,
                          descending: active ? !sort.descending : false,
                        };
                        (onSort ?? setOwnSort)(next);
                      }}
                    >
                      {column.header}
                      <span aria-hidden="true">{active ? (sort.descending ? " ↓" : " ↑") : ""}</span>
                    </button>
                  ) : (
                    column.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {shown.map((row) => (
            <tr key={props.rowKey(row)}>
              {columns.map((column) => (
                <td key={column.key} className={alignment(column)}>
                  {column.render(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
        {columns.some((c) => c.footer !== undefined) && (
          <tfoot>
            <tr>
              {columns.map((column) => (
                <td key={column.key} className={alignment(column)}>
                  {column.footer}
                </td>
              ))}
            </tr>
          </tfoot>
        )}
      </table>
    </div>
  );
}
