// The table of objects, as the rest of the viewer sees it. Nothing here mentions the library that draws it, so
// that library can be changed (to AG Grid, say) by writing another component that takes GridProps: see Grid.tsx.
import type { ReactNode } from "react";

export interface GridColumn<Row> {
  id: string;
  header: string;
  /** Its starting width, in pixels */
  width?: number;
  sortable?: boolean;
  /** Shown right-aligned, as numbers are */
  numeric?: boolean;
  /** What to show in the column's cell of a row */
  cell(row: Row): ReactNode;
}

export interface GridSort {
  columnId: string;
  descending: boolean;
}

/** Where on the page something happened, for placing a menu */
export interface Point {
  x: number;
  y: number;
}

export interface GridProps<Row> {
  columns: GridColumn<Row>[];
  /** The rows loaded so far */
  rows: Row[];
  rowId(row: Row): string;
  /** How rows are sorted. The grid does not sort them itself: it reports what was asked for */
  sort: GridSort[];
  onSortChange(sort: GridSort[]): void;
  selectedRowId?: string | null;
  onRowSelect?(row: Row): void;
  onCellDoubleClick?(row: Row, column: GridColumn<Row>): void;
  /** A right-click on a cell */
  onCellContextMenu?(row: Row, column: GridColumn<Row>, at: Point): void;
  /** Called when the last rows loaded come into view, to load more */
  onEndReached?(): void;
}
