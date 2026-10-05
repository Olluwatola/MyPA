"use client";

import { useMemo } from "react";
import { encode } from "uqr";

/**
 * The Telegram deep link as a QR code, drawn in the browser (no network call). Loaded only on
 * computers, through `next/dynamic` (telegram-step.tsx). One SVG path, one unit per module.
 */
export function TelegramQr({ value }: { value: string }) {
  const { size, path } = useMemo(() => {
    const qr = encode(value, { border: 2 });
    let d = "";
    qr.data.forEach((row, y) =>
      row.forEach((dark, x) => {
        if (dark) d += `M${x} ${y}h1v1h-1z`;
      }),
    );
    return { size: qr.size, path: d };
  }, [value]);

  return (
    <svg
      role="img"
      aria-label="QR code that opens MyPA in Telegram"
      viewBox={`0 0 ${size} ${size}`}
      shapeRendering="crispEdges"
      className="size-44 shrink-0 rounded-md border bg-surface text-ink"
    >
      <path d={path} fill="currentColor" />
    </svg>
  );
}
