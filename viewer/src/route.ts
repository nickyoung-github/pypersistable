// Where the viewer is: which type's table, which object, and as of when. It is kept in the address (after the #),
// so the browser's back button works and an address can be shared.
import { useCallback, useSyncExternalStore } from "react";
import type { AsOf } from "./api/explorer";

export interface Route {
  /** The type whose table is shown */
  type: string | null;
  /** The object shown beside the table */
  object: string | null;
  /** What is shown of the object: "history", "timeline:<state>", or its values if null */
  panel: string | null;
  /** The times everything is read as of: see AsOf. Null for the latest */
  effective: string | null;
  entry: string | null;
}

const KEYS = ["object", "panel", "effective", "entry"] as const;

export function parseRoute(hash: string): Route {
  const [path, search = ""] = hash.replace(/^#\/?/, "").split("?");
  const params = new URLSearchParams(search);
  const [object, panel, effective, entry] = KEYS.map((key) => params.get(key));
  return { type: path ? decodeURIComponent(path) : null, object, panel, effective, entry };
}

export function formatRoute(route: Route): string {
  const params = new URLSearchParams();
  for (const key of KEYS) if (route[key]) params.set(key, route[key]);
  const search = params.size ? `?${params}` : "";
  return `#/${route.type ? encodeURIComponent(route.type) : ""}${search}`;
}

export const asOf = (route: Route): AsOf => ({ effective_time: route.effective, entry_time: route.entry });

const subscribe = (changed: () => void) => {
  window.addEventListener("hashchange", changed);
  return () => window.removeEventListener("hashchange", changed);
};

/** The route, and a function that changes some of it */
export function useRoute(): [Route, (change: Partial<Route>) => void] {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash);
  const navigate = useCallback((change: Partial<Route>) => {
    window.location.hash = formatRoute({ ...parseRoute(window.location.hash), ...change });
  }, []);
  return [parseRoute(hash), navigate];
}
