import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { type Column, DataTable, sortRows } from "./DataTable";

interface Row {
  id: number;
  name: string;
  amount: string | null;
}
const rows: Row[] = [
  { id: 1, name: "INV-10", amount: "900.00" },
  { id: 2, name: "INV-9", amount: "10000000000000000.02" },
  { id: 3, name: "INV-11", amount: null },
  { id: 4, name: "INV-1", amount: "10000000000000000.01" },
];
const name: Column<Row> = { key: "name", header: "Name", render: (r) => r.name, sort: (r) => r.name };
const amount: Column<Row> = {
  key: "amount",
  header: "Amount",
  money: true,
  render: (r) => r.amount ?? "Unknown",
  sort: (r) => r.amount,
};

test("money sorts by exact value, beyond what a float can hold", () => {
  expect(sortRows(rows, amount, false).map((r) => r.id)).toEqual([1, 4, 2, 3]);
});

test("a missing amount stays last in both directions, and is never treated as zero", () => {
  expect(sortRows(rows, amount, true).map((r) => r.id)).toEqual([2, 4, 1, 3]);
});

test("record numbers sort the way people count", () => {
  expect(sortRows(rows, name, false).map((r) => r.name)).toEqual([
    "INV-1",
    "INV-9",
    "INV-10",
    "INV-11",
  ]);
});

const firstCells = () =>
  screen
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("cell")[0]?.textContent);

test("a header sorts by keyboard and announces the direction", async () => {
  const user = userEvent.setup();
  render(<DataTable caption="Test" columns={[name, amount]} rows={rows} rowKey={(r) => r.id} empty="" />);
  await user.tab(); // The scrolling region.
  await user.tab();
  await user.keyboard("{Enter}");
  expect(firstCells()).toEqual(["INV-1", "INV-9", "INV-10", "INV-11"]);
  const header = screen.getByRole("columnheader", { name: /Name/ });
  expect(header.getAttribute("aria-sort")).toBe("ascending");
  await user.keyboard("{Enter}");
  expect(firstCells()[0]).toBe("INV-11");
});

test("with server sorting, the table asks for the order and leaves the rows alone", async () => {
  const onSort = vi.fn();
  render(
    <DataTable
      caption="Test"
      columns={[name, amount]}
      rows={rows}
      rowKey={(r) => r.id}
      empty=""
      sort={{ key: "name", descending: false }}
      onSort={onSort}
    />,
  );
  expect(firstCells()).toEqual(["INV-10", "INV-9", "INV-11", "INV-1"]);
  await userEvent.click(screen.getByRole("button", { name: /Name/ }));
  expect(onSort).toHaveBeenCalledWith({ key: "name", descending: true });
});

test("no rows shows the reason instead of an empty table", () => {
  render(<DataTable caption="Test" columns={[name]} rows={[]} rowKey={(r) => r.id} empty="No invoices match." />);
  expect(screen.getByText("No invoices match.")).toBeTruthy();
  expect(screen.queryByRole("table")).toBeNull();
});
