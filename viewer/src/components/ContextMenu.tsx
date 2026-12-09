import { useEffect } from "react";
import type { Point } from "../grid/Grid";

export interface MenuItem {
  label: string;
  run(): void;
}

/** A menu at a point on the page. It closes when an item is chosen, on a click elsewhere, or on Escape */
export function ContextMenu({ at, items, onClose }: { at: Point; items: MenuItem[]; onClose(): void }) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    window.addEventListener("click", onClose);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("click", onClose);
      window.removeEventListener("keydown", onKey);
    };
  }, [onClose]);
  return (
    <ul className="menu" role="menu" style={{ left: at.x, top: at.y }}>
      {items.map((item) => (
        <li key={item.label} role="none">
          <button role="menuitem" onClick={item.run}>
            {item.label}
          </button>
        </li>
      ))}
    </ul>
  );
}
