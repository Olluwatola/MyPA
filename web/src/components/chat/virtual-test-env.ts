import { beforeAll } from "vitest";

/**
 * jsdom has no layout, so a virtualized scroll container reports `clientHeight: 0` and the
 * virtualizer renders zero rows. Give elements a viewport height so the visible range is non-empty;
 * row heights still fall back to `estimateSize` (ResizeObserver is a no-op in jsdom). Real
 * measurement, scroll anchoring and bottom-sticking can only be verified in a browser.
 */
export function stubVirtualViewport(height = 600): void {
  beforeAll(() => {
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => height });
  });
}
