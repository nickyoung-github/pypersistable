import { SCHEMAS } from "./test-fakes";
import { formatValue, shortId } from "./format";
import { formatRoute, parseRoute } from "./route";

const types = Object.fromEntries(SCHEMAS.Customer.columns.map((column) => [column.name, column.type]));

test("values are shown as their kind", () => {
  expect(formatValue(null, types.name)).toBe("");
  expect(formatValue("Ann", types.name)).toBe("Ann");
  // A decimal loses the zeros that pad it, and no more
  expect(formatValue("98.500", types.balance)).toBe("98.5");
  expect(formatValue("11.000", types.balance)).toBe("11");
  expect(formatValue("100", types.balance)).toBe("100");
  expect(formatValue(["vip", "new"], types.tags)).toBe("vip, new");
  expect(formatValue([1, 2, 3, 4, 5, 6])).toBe("1, 2, 3, 4, 5, … (6)");
  expect(formatValue({ holidays: { "2022-12-26": "Boxing Day" }, name: null }, SCHEMAS.Calendar.columns[1].type)).toBe(
    "holidays: 2022-12-26: Boxing Day",
  );
  expect(formatValue(true)).toBe("true");
});

test("a reference is shown as a short id", () => {
  const long = `Address/${"a1b2c3d4".repeat(8)}`;
  expect(formatValue(long, types.address)).toBe("Address/a1b2c3d4…");
  expect(shortId("Address/london")).toBe("Address/london");
});

test("the route is held in the address", () => {
  const route = {
    type: "Customer",
    object: "Customer/ann",
    panel: "timeline:CalendarState",
    effective: null,
    entry: "2026-12-09T12:00:00.000Z",
  };
  expect(parseRoute(formatRoute(route))).toEqual(route);
  expect(parseRoute("")).toEqual({ type: null, object: null, panel: null, effective: null, entry: null });
  expect(formatRoute(parseRoute("#/Customer"))).toBe("#/Customer");
});
