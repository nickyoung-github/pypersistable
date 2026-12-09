import { fireEvent, render, screen, within } from "@testing-library/react";
import { Grid, type GridColumn, type GridSort } from "./Grid";

interface Person {
  id: string;
  name: string;
  age: number;
}

const PEOPLE: Person[] = [
  { id: "a", name: "Ann", age: 41 },
  { id: "b", name: "Bob", age: 29 },
  { id: "c", name: "Cat", age: 35 },
];
const COLUMNS: GridColumn<Person>[] = [
  { id: "name", header: "Name", sortable: true, cell: (person) => person.name },
  { id: "age", header: "Age", sortable: true, numeric: true, cell: (person) => person.age },
  { id: "id", header: "Id", cell: (person) => person.id },
];

function setup(sort: GridSort[] = [], selected: string | null = null) {
  const on = {
    sort: vi.fn(),
    select: vi.fn(),
    doubleClick: vi.fn(),
    menu: vi.fn(),
    end: vi.fn(),
  };
  render(
    <Grid
      columns={COLUMNS}
      rows={PEOPLE}
      rowId={(person) => person.id}
      sort={sort}
      onSortChange={on.sort}
      selectedRowId={selected}
      onRowSelect={on.select}
      onCellDoubleClick={on.doubleClick}
      onCellContextMenu={on.menu}
      onEndReached={on.end}
    />,
  );
  return on;
}

test("shows a row for each object and a cell for each column", () => {
  setup([], "b");
  const rows = screen.getAllByRole("row").slice(1);
  expect(rows.map((row) => within(row).getAllByRole("gridcell").map((cell) => cell.textContent))).toEqual([
    ["Ann", "41", "a"],
    ["Bob", "29", "b"],
    ["Cat", "35", "c"],
  ]);
  expect(rows.map((row) => row.getAttribute("aria-selected"))).toEqual(["false", "true", "false"]);
  expect(screen.getByText("41").className).toContain("numeric");
});

test("a click on a header asks for a sort: ascending, then descending, then none", () => {
  const on = setup();
  fireEvent.click(screen.getByText("Name"));
  expect(on.sort).toHaveBeenLastCalledWith([{ columnId: "name", descending: false }]);
  // A column that is not sortable asks for nothing
  fireEvent.click(screen.getByText("Id"));
  expect(on.sort).toHaveBeenCalledTimes(1);
});

test("a click on a sorted header reverses it, then removes it. Shift adds a column to the sort", () => {
  const ascending = [{ columnId: "name", descending: false }];
  let on = setup(ascending);
  expect(screen.getByRole("columnheader", { name: /Name/ }).getAttribute("aria-sort")).toBe("ascending");
  fireEvent.click(screen.getByText("Name"));
  expect(on.sort).toHaveBeenLastCalledWith([{ columnId: "name", descending: true }]);
  fireEvent.click(screen.getByText("Age"), { shiftKey: true });
  expect(on.sort).toHaveBeenLastCalledWith([...ascending, { columnId: "age", descending: false }]);
  fireEvent.click(screen.getByText("Age"));
  expect(on.sort).toHaveBeenLastCalledWith([{ columnId: "age", descending: false }]);

  document.body.innerHTML = "";
  on = setup([{ columnId: "name", descending: true }]);
  fireEvent.click(screen.getByText("Name"));
  expect(on.sort).toHaveBeenLastCalledWith([]);
});

test("reports clicks, double-clicks and right-clicks on rows and cells", () => {
  const on = setup();
  fireEvent.click(screen.getByText("Bob"));
  expect(on.select).toHaveBeenLastCalledWith(PEOPLE[1]);
  fireEvent.doubleClick(screen.getByText("35"));
  expect(on.doubleClick).toHaveBeenLastCalledWith(PEOPLE[2], COLUMNS[1]);
  fireEvent.contextMenu(screen.getByText("Ann"), { clientX: 30, clientY: 40 });
  expect(on.menu).toHaveBeenLastCalledWith(PEOPLE[0], COLUMNS[0], { x: 30, y: 40 });
});

test("the arrow keys move the selection", () => {
  const on = setup([], "b");
  const grid = screen.getByRole("grid");
  fireEvent.keyDown(grid, { key: "ArrowDown" });
  expect(on.select).toHaveBeenLastCalledWith(PEOPLE[2]);
  fireEvent.keyDown(grid, { key: "ArrowUp" });
  expect(on.select).toHaveBeenLastCalledWith(PEOPLE[0]);
  fireEvent.keyDown(grid, { key: "Enter" });
  expect(on.select).toHaveBeenCalledTimes(2);
});

test("asks for more rows once the last of them is in view", () => {
  expect(setup().end).toHaveBeenCalled();
});
