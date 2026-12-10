import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useExplorer } from "../context";

/** The types in the store, with a box to search them by name */
export function TypeList({ chosen, onChoose }: { chosen: string | null; onChoose(typeName: string): void }) {
  const explorer = useExplorer();
  const types = useQuery({ queryKey: ["types"], queryFn: () => explorer.types() });
  const [search, setSearch] = useState("");
  const found = (types.data ?? []).filter((type) => type.name.toLowerCase().includes(search.toLowerCase()));
  return (
    <nav className="types" aria-label="Types">
      <input
        type="search"
        aria-label="Search types"
        placeholder="Search types"
        value={search}
        onChange={(event) => setSearch(event.target.value)}
      />
      {types.error && <div className="note error">{types.error.message}</div>}
      <ul>
        {found.map((type) => (
          <li key={type.name}>
            <button className={type.name === chosen ? "type chosen" : "type"} onClick={() => onChoose(type.name)}>
              {type.name}
              {type.states.length > 0 && <span className="badge">timelined</span>}
            </button>
          </li>
        ))}
      </ul>
    </nav>
  );
}
