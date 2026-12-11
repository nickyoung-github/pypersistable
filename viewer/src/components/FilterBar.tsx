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
  ["one_of", "is one of"],
  ["is_null", "is empty"],
];
const label = (op: Op) => OPS.find(([id]) => id === op)?.[1] ?? op;
// Kinds whose values are numbers or true/false, which contain nothing: "contains" would never find one
const WITHOUT_CONTAINS = ["integer", "number", "boolean"];

/** A number typed into the box is compared as one, true or false chosen as that, and anything else as text */
function typed(text: string, column: Column) {
  if (column.type.kind === "boolean") return text === "true";
  if (["integer", "number"].includes(column.type.kind) && text.trim() && !Number.isNaN(Number(text)))
    return Number(text);
  return text;
}

/** What a filter compares with, as its chip shows it */
const shown = (value: Filter["value"]) => (Array.isArray(value) ? value.join(", ") : String(value));

interface FilterBarProps {
  columns: Column[];
  filters: Filter[];
  onChange(filters: Filter[]): void;
}

/** The conditions the objects shown must meet: each a chip that can be removed, and a row to add another */
export function FilterBar({ columns, filters, onChange }: FilterBarProps) {
  const queryable = columns.filter((column) => column.queryable && !column.state);
  const [name, setName] = useState("");
  const [chosen, setOp] = useState<Op>("contains");
  const [text, setText] = useState("");
  const column = queryable.find((c) => c.name === name) ?? queryable[0];
  // The comparisons which can find something in this column, and "=" if the one chosen is not among them
  const offered = OPS.filter(([id]) => id !== "contains" || !WITHOUT_CONTAINS.includes(column?.type.kind ?? ""));
  const op = offered.some(([id]) => id === chosen) ? chosen : "equals";
  // Chosen, where typed text could be neither: which would otherwise be taken for false
  const boolean = column?.type.kind === "boolean";
  const given = boolean && text !== "false" ? "true" : text;
  const add = () => {
    if (!column || (op !== "is_null" && !given)) return;
    const value =
      op === "is_null"
        ? null
        : op === "one_of"
          ? given.split(",").map((each) => typed(each.trim(), column))
          : typed(given, column);
    onChange([...filters, { path: [column.name], op, value }]);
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
          {filter.path.join(" › ")} {label(filter.op)} {filter.op === "is_null" ? "" : shown(filter.value)}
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
        {offered.map(([id, text]) => (
          <option key={id} value={id}>
            {text}
          </option>
        ))}
      </select>
      {op !== "is_null" &&
        (boolean ? (
          <select aria-label="Value" value={given} onChange={(event) => setText(event.target.value)}>
            <option>true</option>
            <option>false</option>
          </select>
        ) : (
          <input
            aria-label="Value"
            placeholder={op === "one_of" ? "values, with commas between" : "value"}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
        ))}
      <button type="submit">Add filter</button>
    </form>
  );
}
