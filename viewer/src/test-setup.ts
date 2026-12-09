// The test environment has no layout, so everything has no size and the grid would draw no rows. Give every
// element a size, and stand in for the observer the grid uses to hear of a change of size.
const SIZE = { width: 900, height: 600 };

globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

for (const [name, value] of [
  ["offsetWidth", SIZE.width],
  ["offsetHeight", SIZE.height],
  ["clientWidth", SIZE.width],
  ["clientHeight", SIZE.height],
] as const) {
  Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get: () => value });
}
HTMLElement.prototype.getBoundingClientRect = () => ({ ...SIZE, x: 0, y: 0, top: 0, left: 0, right: 900, bottom: 600, toJSON() {} });
