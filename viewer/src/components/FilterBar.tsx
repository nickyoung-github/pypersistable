import { useState } from "react";
import type { Column, Filter, Op } from "../api/explorer";

const OPS: [Op, string][] = [
  ["contains", "contains"],
  ["equals", "="],
  ["not_equals", "≠"],
  ["less", "<"],
  ["less_or_equal", "≤"],
  ["greater", ">"],
  ["greater_or_equal", "≥"],
  ["is_null", "is empty"],
];
const label = (op: Op) => OPS.find(([id]) => id === op)?.[1] ?? op;

/** A number or true/false typed into the box is compared as one, and anything else as text */
function typed(text: string, column?: Column) {
  if (column?.type.kind === "boolean") return text.toLowerCase() === "true";
  if (column && ["integer", "number"].includes(column.type.kind) && text.trim() && !Number.isNaN(Number(text)))
    return Number(text);
  return text;
}

interface FilterBarProps {
  columns: Column[];
  filters: Filter[];
  onChange(filters: Filter[]): void;
}

/** The conditions the objects shown must meet: each a chip that can be removed, and a row to add another */
export function FilterBar({ columns, filters, onChange }: FilterBarProps) {
  const queryable = columns.filter((column) => column.queryable && !column.state);
  const [name, setName] = useState("");
  const [op, setOp] = useState<Op>("contains");
  const [text, setText] = useState("");
  const column = queryable.find((c) => c.name === name) ?? queryable[0];
  const add = () => {
    if (!column || (op !== "is_null" && !text)) return;
    onChange([...filters, { path: [column.name], op, value: op === "is_null" ? null : typed(text, column) }]);
    setText("");
  };
  return (
    <form
      className="filters"
      aria-label="Filters"
      onSubmit={(event) => {
        event.preventDefault();
        add();
      }}
    >
      {filters.map((filter, index) => (
        <span key={index} className="chip">
          {filter.path.join(" › ")} {label(filter.op)} {filter.op === "is_null" ? "" : String(filter.value)}
          <button
            type="button"
            className="plain"
            aria-label="Remove filter"
            onClick={() => onChange(filters.filter((_, i) => i !== index))}
          >
            ✕
          </button>
        </span>
      ))}
      <select aria-label="Column" value={column?.name ?? ""} onChange={(event) => setName(event.target.value)}>
        {queryable.map((c) => (
          <option key={c.name}>{c.name}</option>
        ))}
      </select>
      <select aria-label="Comparison" value={op} onChange={(event) => setOp(event.target.value as Op)}>
        {OPS.map(([id, text]) => (
          <option key={id} value={id}>
            {text}
          </option>
        ))}
      </select>
      {op !== "is_null" && (
        <input aria-label="Value" placeholder="value" value={text} onChange={(event) => setText(event.target.value)} />
      )}
      <button type="submit">Add filter</button>
    </form>
  );
}
