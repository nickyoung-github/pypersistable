// The table of one type's objects, each as it currently is
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useCallback, useMemo, useState } from "react";
import { type AsOf, type Column, type Filter, type Row, type TypeSchema } from "../api/explorer";
import { useExplorer } from "../context";
import { formatValue, isNumeric, shortId } from "../format";
import { Grid, type GridColumn, type GridSort, type Point } from "../grid/Grid";
import { ContextMenu, type MenuItem } from "./ContextMenu";
import { FilterBar } from "./FilterBar";

const PAGE = 100;
const WIDTHS: Record<string, number> = { boolean: 80, integer: 100, number: 110, decimal: 120, date: 110, struct: 260 };

/** The id of the object a cell refers to, if it holds a reference */
const referenced = (row: Row, column?: Column) => {
  const value = column && row.values[column.name];
  return column?.type.kind === "reference" && typeof value === "string" ? value : null;
};

function gridColumns(schema: TypeSchema): GridColumn<Row>[] {
  return schema.columns.map((column) => ({
    id: column.name,
    header: column.name,
    width: WIDTHS[column.type.kind] ?? 170,
    sortable: column.queryable,
    numeric: isNumeric(column.type),
    cell: (row) => {
      const value = row.values[column.name] ?? null;
      const text = formatValue(value, column.type);
      return referenced(row, column) ? <span className="reference">{text}</span> : text;
    },
  }));
}

interface ObjectTableProps {
  typeName: string;
  asOf: AsOf;
  selected: string | null;
  /** Called to show an object beside the table: its values, or the panel named */
  onInspect(objectId: string, panel?: string | null): void;
  /** Called to go to an object that is referred to */
  onOpen(objectId: string): void;
}

export function ObjectTable({ typeName, asOf, selected, onInspect, onOpen }: ObjectTableProps) {
  const explorer = useExplorer();
  const [sort, setSort] = useState<GridSort[]>([]);
  const [filters, setFilters] = useState<Filter[]>([]);
  const [menu, setMenu] = useState<{ row: Row; column: Column | undefined; at: Point } | null>(null);

  const schema = useQuery({ queryKey: ["schema", typeName], queryFn: () => explorer.schema(typeName) });
  // Later pages are read as of the first, so they are of the same objects whatever is written meanwhile
  const pages = useInfiniteQuery({
    queryKey: ["objects", typeName, sort, filters, asOf],
    initialPageParam: { offset: 0, as_of: asOf },
    queryFn: ({ pageParam }) =>
      explorer.objects(typeName, {
        filters,
        sort: sort.map((s) => ({ path: [s.columnId], descending: s.descending })),
        limit: PAGE,
        ...pageParam,
      }),
    getNextPageParam: (last, all) => {
      const loaded = all.reduce((count, page) => count + page.rows.length, 0);
      return loaded < last.total ? { offset: loaded, as_of: last.as_of } : undefined;
    },
  });
  const rows = useMemo(() => (pages.data?.pages.flatMap((page) => page.rows) ?? []) as Row[], [pages.data]);
  const columns = useMemo(() => (schema.data ? gridColumns(schema.data) : []), [schema.data]);
  const total = pages.data?.pages[0]?.total;
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = pages;
  const more = useCallback(() => {
    if (hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);
  const columnOf = (column: GridColumn<Row>) => schema.data?.columns.find((c) => c.name === column.id);

  const items = (row: Row, column?: Column): MenuItem[] => {
    const reference = referenced(row, column);
    return [
      ...(reference ? [{ label: `Go to ${shortId(reference)}`, run: () => onOpen(reference) }] : []),
      { label: "Show values", run: () => onInspect(row.object_id, null) },
      { label: "Show history", run: () => onInspect(row.object_id, "history") },
      ...(schema.data?.states ?? []).map((state) => ({
        label: `Show ${state} events`,
        run: () => onInspect(row.object_id, `timeline:${state}`),
      })),
      { label: "Copy object id", run: () => void navigator.clipboard?.writeText(row.object_id) },
    ];
  };

  const error = schema.error ?? pages.error;
  return (
    <section className="table" aria-label={typeName}>
      <header className="table-head">
        <h2>{typeName}</h2>
        <span className="count">
          {total === undefined ? "Loading…" : `${rows.length} of ${total} object${total === 1 ? "" : "s"}`}
        </span>
      </header>
      {schema.data && <FilterBar columns={schema.data.columns} filters={filters} onChange={setFilters} />}
      {error && <div className="note error">{error.message}</div>}
      <Grid
        columns={columns}
        rows={rows}
        rowId={(row) => row.object_id}
        sort={sort}
        onSortChange={setSort}
        selectedRowId={selected}
        onRowSelect={(row) => onInspect(row.object_id)}
        onCellDoubleClick={(row, column) => {
          const reference = referenced(row, columnOf(column));
          if (reference) onOpen(reference);
          else onInspect(row.object_id, null);
        }}
        onCellContextMenu={(row, column, at) => setMenu({ row, column: columnOf(column), at })}
        onEndReached={more}
      />
      {menu && <ContextMenu at={menu.at} items={items(menu.row, menu.column)} onClose={() => setMenu(null)} />}
    </section>
  );
}
