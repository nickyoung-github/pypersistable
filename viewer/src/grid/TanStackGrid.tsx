// The grid drawn with TanStack Table (for the columns and their widths) and TanStack Virtual (so that only the
// rows in view are drawn). This is the only file that knows about either: see Grid.tsx.
import {
  columnResizingFeature,
  columnSizingFeature,
  tableFeatures,
  useTable,
  type RowData,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, type KeyboardEvent, type MouseEvent } from "react";
import type { GridColumn, GridProps, GridSort } from "./types";

const features = tableFeatures({ columnSizingFeature, columnResizingFeature });
const ROW_HEIGHT = 30;

/** The sort after a click on a column's header: ascending, then descending, then not sorted. With shift held,
 * the column is added to the others sorted on. Without, it replaces them. */
function nextSort(sort: GridSort[], columnId: string, add: boolean): GridSort[] {
  const current = sort.find((s) => s.columnId === columnId);
  const others = add ? sort.filter((s) => s.columnId !== columnId) : [];
  if (!current) return [...others, { columnId, descending: false }];
  return current.descending ? others : [...others, { columnId, descending: true }];
}

export function TanStackGrid<Row extends RowData>(props: GridProps<Row>) {
  const { rows, sort, selectedRowId, onEndReached } = props;
  const byId = useMemo(() => new Map(props.columns.map((c) => [c.id, c])), [props.columns]);
  const columns = useMemo(
    () => props.columns.map((c) => ({ id: c.id, header: c.header, size: c.width ?? 160, minSize: 48 })),
    [props.columns],
  );
  const table = useTable<typeof features, Row>({
    features,
    columns,
    data: rows,
    getRowId: props.rowId,
    columnResizeMode: "onChange",
  });
  const headers = table.getHeaderGroups()[0]?.headers ?? [];
  const width = headers.reduce((total, header) => total + header.getSize(), 0);

  const scroller = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scroller.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 12,
  });
  const visible = virtualizer.getVirtualItems();
  const last = visible.at(-1)?.index ?? -1;
  useEffect(() => {
    if (rows.length && last >= rows.length - 1) onEndReached?.();
  }, [last, rows.length, onEndReached]);

  const selected = rows.findIndex((row) => props.rowId(row) === selectedRowId);
  const onKeyDown = (event: KeyboardEvent) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    const index = Math.min(rows.length - 1, Math.max(0, selected + (step ?? 0)));
    if (!step || !rows.length || index === selected) return;
    event.preventDefault();
    props.onRowSelect?.(rows[index]);
    virtualizer.scrollToIndex(index);
  };

  const cells = (row: Row) =>
    headers.map((header) => {
      const column = byId.get(header.column.id) as GridColumn<Row>;
      const onContextMenu = (event: MouseEvent) => {
        if (!props.onCellContextMenu) return;
        event.preventDefault();
        props.onCellContextMenu(row, column, { x: event.clientX, y: event.clientY });
      };
      return (
        <div
          key={column.id}
          role="gridcell"
          className={column.numeric ? "grid-cell numeric" : "grid-cell"}
          style={{ width: header.getSize() }}
          onDoubleClick={() => props.onCellDoubleClick?.(row, column)}
          onContextMenu={onContextMenu}
        >
          {column.cell(row)}
        </div>
      );
    });

  return (
    <div ref={scroller} className="grid" role="grid" tabIndex={0} onKeyDown={onKeyDown}>
      <div className="grid-header" role="row" style={{ width }}>
        {headers.map((header) => {
          const column = byId.get(header.column.id) as GridColumn<Row>;
          const position = sort.findIndex((s) => s.columnId === column.id);
          const sorted = sort[position];
          return (
            <div
              key={column.id}
              role="columnheader"
              aria-sort={sorted ? (sorted.descending ? "descending" : "ascending") : "none"}
              className={column.sortable ? "grid-head sortable" : "grid-head"}
              style={{ width: header.getSize() }}
              onClick={(event) => column.sortable && props.onSortChange(nextSort(sort, column.id, event.shiftKey))}
            >
              <span className="grid-head-name">{column.header}</span>
              {sorted && (
                <span className="grid-sort">
                  {sorted.descending ? "▼" : "▲"}
                  {sort.length > 1 ? position + 1 : ""}
                </span>
              )}
              <span
                className="grid-resizer"
                onMouseDown={header.getResizeHandler()}
                onTouchStart={header.getResizeHandler()}
                onClick={(event) => event.stopPropagation()}
              />
            </div>
          );
        })}
      </div>
      <div style={{ height: virtualizer.getTotalSize(), width, position: "relative" }}>
        {visible.map((item) => {
          const row = rows[item.index];
          const id = props.rowId(row);
          return (
            <div
              key={id}
              role="row"
              aria-selected={id === selectedRowId}
              className={id === selectedRowId ? "grid-row selected" : "grid-row"}
              style={{ height: ROW_HEIGHT, transform: `translateY(${item.start}px)` }}
              onClick={() => props.onRowSelect?.(row)}
            >
              {cells(row)}
            </div>
          );
        })}
      </div>
    </div>
  );
}
