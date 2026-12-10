// How values are shown as text
import { typeOf, type Json, type ValueType } from "./api/explorer";

const NUMERIC = new Set(["integer", "number", "decimal"]);
export const isNumeric = (type: ValueType) => NUMERIC.has(type.kind);

/** An object id short enough to read: ids are long hashes, so only the start of one is shown */
export function shortId(objectId: string): string {
  const type = typeOf(objectId);
  const name = objectId.slice(type.length + 1);
  return name.length > 12 ? `${type}/${name.slice(0, 8)}…` : objectId;
}

/** A time as text, in the viewer's own time zone */
export const formatTime = (time: string) =>
  new Date(time).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" });

/** A decimal without the zeros that pad it to a fixed number of places: "98.500" is shown as "98.5" */
const trimmed = (decimal: string) => (decimal.includes(".") ? decimal.replace(/\.?0+$/, "") : decimal);

const some = (parts: string[], limit: number) =>
  parts.length > limit ? `${parts.slice(0, limit).join(", ")}, … (${parts.length})` : parts.join(", ");

/** A value on one line, as in a cell of a table. `type` says what it is, where that is known */
export function formatValue(value: Json, type?: ValueType | null): string {
  if (value === null) return "";
  if (Array.isArray(value)) return some(value.map((item) => formatValue(item, type?.items)), 5);
  if (typeof value === "object") {
    const fields = new Map(type?.fields.map((field) => [field.name, field.type]));
    const entries = Object.entries(value).filter(([, held]) => held !== null);
    return some(entries.map(([key, held]) => `${key}: ${formatValue(held, fields.get(key) ?? type?.items)}`), 3);
  }
  if (typeof value === "string") {
    if (type?.kind === "reference") return shortId(value);
    if (type?.kind === "datetime") return formatTime(value);
    if (type?.kind === "decimal") return trimmed(value);
  }
  return String(value);
}
