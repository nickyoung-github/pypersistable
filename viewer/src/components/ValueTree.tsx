// An object's values as a tree, so that nested values (structs, lists, maps) and the objects it refers to can be
// opened up in place.
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { typeOf, type AsOf, type Column, type Json, type ValueType, type Values } from "../api/explorer";
import { useExplorer } from "../context";
import { formatValue } from "../format";

interface TreeProps {
  /** Called to go to an object that is referred to */
  onOpen(objectId: string): void;
  /** The times referenced objects are read as of */
  asOf: AsOf;
}

interface NodeProps extends TreeProps {
  label: string;
  value: Json;
  type?: ValueType | null;
  depth: number;
  changed?: boolean;
}

/** The label and type of each thing held in a nested value */
function children(value: Json, type?: ValueType | null): [string, Json, ValueType | null | undefined][] {
  if (Array.isArray(value)) return value.map((item, index) => [String(index), item, type?.items]);
  if (value === null || typeof value !== "object") return [];
  const fields = new Map(type?.fields.map((field) => [field.name, field.type]));
  return Object.entries(value).map(([key, held]) => [key, held, fields.get(key) ?? type?.items]);
}

/** The fields of the object a reference refers to, read when the reference is opened */
function Referenced({ objectId, depth, ...tree }: TreeProps & { objectId: string; depth: number }) {
  const explorer = useExplorer();
  const object = useQuery({
    queryKey: ["read", objectId, tree.asOf],
    queryFn: () => explorer.read(objectId, tree.asOf),
  });
  const schema = useQuery({ queryKey: ["schema", typeOf(objectId)], queryFn: () => explorer.schema(typeOf(objectId)) });
  if (object.error) return <div className="tree-note">{object.error.message}</div>;
  if (!object.data || !schema.data) return <div className="tree-note">Loading…</div>;
  return <ObjectTree values={object.data.values as Values} columns={schema.data.columns} depth={depth} {...tree} />;
}

function Node({ label, value, type, depth, changed, ...tree }: NodeProps) {
  const reference = type?.kind === "reference" && typeof value === "string";
  const nested = value !== null && typeof value === "object";
  const [open, setOpen] = useState(nested && depth < 1);
  let held: ReactNode = null;
  if (open && reference) held = <Referenced objectId={value} depth={depth + 1} {...tree} />;
  else if (open) {
    held = children(value, type).map(([key, item, itemType]) => (
      <Node key={key} label={key} value={item} type={itemType} depth={depth + 1} {...tree} />
    ));
  }
  return (
    <div className={changed ? "tree-node changed" : "tree-node"}>
      <div
        className="tree-line"
        style={{ paddingLeft: depth * 14 }}
        onDoubleClick={() => reference && tree.onOpen(value)}
        title={reference ? "Double-click to go to this object" : undefined}
      >
        {nested || reference ? (
          <button className="tree-toggle" aria-label={open ? `Close ${label}` : `Open ${label}`} onClick={() => setOpen(!open)}>
            {open ? "▾" : "▸"}
          </button>
        ) : (
          <span className="tree-toggle" />
        )}
        <span className="tree-label">{label}</span>
        <span className={reference ? "tree-value reference" : value === null ? "tree-value null" : "tree-value"}>
          {value === null ? "null" : formatValue(value, type)}
        </span>
        {reference && (
          <button className="tree-go" aria-label={`Go to ${label}`} onClick={() => tree.onOpen(value)}>
            →
          </button>
        )}
      </div>
      {held}
    </div>
  );
}

interface ObjectTreeProps extends TreeProps {
  values: Values;
  columns: Column[];
  /** The names of the columns to mark as changed */
  changed?: string[];
  depth?: number;
}

/** The values of one object, a line for each column */
export function ObjectTree({ values, columns, changed = [], depth = 0, ...tree }: ObjectTreeProps) {
  return (
    <div className="tree">
      {columns.map((column) => (
        <Node
          key={column.name}
          label={column.name}
          value={values[column.name] ?? null}
          type={column.type}
          depth={depth}
          changed={changed.includes(column.name)}
          {...tree}
        />
      ))}
    </div>
  );
}

/** Any value as a tree, where there are no columns to describe it */
export function ValueTree({ label, value, type, ...tree }: TreeProps & { label: string; value: Json; type?: ValueType }) {
  return (
    <div className="tree">
      <Node label={label} value={value} type={type} depth={0} {...tree} />
    </div>
  );
}
