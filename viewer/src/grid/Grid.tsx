// The grid the viewer uses. To change the library that draws the table, write another component that takes
// GridProps and export it from here: nothing else in the viewer needs to change.
export { TanStackGrid as Grid } from "./TanStackGrid";
export type { GridColumn, GridProps, GridSort, Point } from "./types";
