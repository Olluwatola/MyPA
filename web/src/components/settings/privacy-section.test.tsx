import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import type { components } from "@/lib/api/schema";
import { renderWithProviders } from "@/test/render";
import { API, server } from "@/test/server";
import { PrivacySection } from "./privacy-section";

type MemoryItem = components["schemas"]["MemoryItemRead"];

function item(overrides: Partial<MemoryItem> = {}): MemoryItem {
  return {
    id: "mem-1",
    source_type: "conversation",
    source_channel: "telegram",
    summary: "Prefers morning meetings",
    created_at: "2026-11-30T09:00:00Z",
    ...overrides,
  };
}

function page(items: MemoryItem[], has_more = false) {
  return HttpResponse.json({
    data: items,
    total_count: items.length,
    has_more,
    page: 1,
    items_per_page: 50,
  });
}

const deletes: string[] = [];
afterEach(() => (deletes.length = 0));

describe("PrivacySection", () => {
  it("lists stored memory with its summary and meta", async () => {
    server.use(http.get(`${API}/memory`, () => page([item()])));
    renderWithProviders(<PrivacySection />);

    expect(await screen.findByText("Prefers morning meetings")).toBeInTheDocument();
    expect(screen.getByText(/Conversation · Telegram · Added/)).toBeInTheDocument();
  });

  it("shows the empty state when nothing is stored", async () => {
    server.use(http.get(`${API}/memory`, () => page([])));
    renderWithProviders(<PrivacySection />);

    expect(await screen.findByText("Nothing stored yet.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clear all" })).toBeInTheDocument();
  });

  it("deletes one item optimistically", async () => {
    server.use(
      http.get(`${API}/memory`, () => page([item({ id: "mem-1" }), item({ id: "mem-2", summary: "Lives in Lagos" })])),
      http.delete(`${API}/memory/:id`, ({ params }) => {
        deletes.push(params.id as string);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithProviders(<PrivacySection />);

    const row = (await screen.findByText("Prefers morning meetings")).closest("li")!;
    await userEvent.click(within(row).getByRole("button", { name: "Delete memory item" }));
    await userEvent.click(await screen.findByRole("button", { name: "Delete" }));

    await waitFor(() => expect(screen.queryByText("Prefers morning meetings")).not.toBeInTheDocument());
    expect(deletes).toEqual(["mem-1"]);
    expect(screen.getByText("Lives in Lagos")).toBeInTheDocument();
  });

  it("clears all memory behind a confirm", async () => {
    let cleared = false;
    server.use(
      http.get(`${API}/memory`, () => page(cleared ? [] : [item()])),
      http.delete(`${API}/memory`, () => {
        cleared = true;
        return HttpResponse.json({ deleted: 3 });
      }),
    );
    renderWithProviders(<PrivacySection />);

    await userEvent.click(await screen.findByRole("button", { name: "Clear all" }));
    await userEvent.click(await screen.findByRole("button", { name: "Clear all memory" }));

    await waitFor(() => expect(cleared).toBe(true));
    expect(await screen.findByText("Nothing stored yet.")).toBeInTheDocument();
  });
});
