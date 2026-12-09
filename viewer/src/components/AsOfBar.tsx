import type { Route } from "../route";

// The value of a date-and-time input is local time without a zone. The route holds times in UTC
const toInput = (time: string | null) => {
  if (!time) return "";
  const date = new Date(time);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 19);
};
const fromInput = (value: string) => (value ? new Date(value).toISOString() : null);

/** The times everything is read as of. Left empty, the latest is shown */
export function AsOfBar({ route, onChange }: { route: Route; onChange(change: Partial<Route>): void }) {
  return (
    <div className="asof">
      <label>
        Effective as of
        <input
          type="datetime-local"
          step={1}
          value={toInput(route.effective)}
          onChange={(event) => onChange({ effective: fromInput(event.target.value) })}
        />
      </label>
      <label>
        Known as of
        <input
          type="datetime-local"
          step={1}
          value={toInput(route.entry)}
          onChange={(event) => onChange({ entry: fromInput(event.target.value) })}
        />
      </label>
      {(route.effective || route.entry) && (
        <button onClick={() => onChange({ effective: null, entry: null })}>Latest</button>
      )}
    </div>
  );
}
