import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import { navigation } from "@/test/navigation-mock";
import { renderWithProviders } from "@/test/render";
import { API, server } from "@/test/server";
import { AccountSection } from "./account-section";

async function fillPassword() {
  await userEvent.type(await screen.findByLabelText("Current password"), "old-secret");
  await userEvent.type(screen.getByLabelText("New password"), "new-secret-123");
  await userEvent.click(screen.getByRole("button", { name: "Change password" }));
}

describe("AccountSection", () => {
  let saved: unknown;
  beforeEach(() => {
    saved = undefined;
    server.use(
      http.get(`${API}/briefing/settings`, () => HttpResponse.json({ nicknames: "" })),
      http.patch(`${API}/briefing/settings`, async ({ request }) => {
        saved = await request.json();
        return HttpResponse.json(saved as object);
      }),
    );
  });

  it("saves the names people call you when the field loses focus", async () => {
    renderWithProviders(<AccountSection />);
    await userEvent.type(await screen.findByLabelText("What people call you"), "Tola, TJ");
    await userEvent.tab();
    await waitFor(() => expect(saved).toEqual({ nicknames: "Tola, TJ" }));
  });

  it("shows the signed-in email", async () => {
    renderWithProviders(<AccountSection />);
    expect(await screen.findByText("ada@example.com")).toBeInTheDocument();
  });

  it("changes the password and clears the form on success", async () => {
    let sent: unknown;
    server.use(
      http.patch(`${API}/users/me/password`, async ({ request }) => {
        sent = await request.json();
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithProviders(<AccountSection />);

    await fillPassword();

    await waitFor(() =>
      expect(sent).toEqual({ current_password: "old-secret", new_password: "new-secret-123" }),
    );
    await waitFor(() => expect(screen.getByLabelText("Current password")).toHaveValue(""));
  });

  it("maps a 401 to 'Current password is incorrect'", async () => {
    server.use(
      http.patch(`${API}/users/me/password`, () =>
        HttpResponse.json({ detail: "Wrong password" }, { status: 401 }),
      ),
    );
    renderWithProviders(<AccountSection />);

    await fillPassword();

    expect(await screen.findByText("Current password is incorrect.")).toBeInTheDocument();
  });

  it("maps a 400 to the Google-managed message", async () => {
    server.use(
      http.patch(`${API}/users/me/password`, () =>
        HttpResponse.json({ detail: "OAuth only" }, { status: 400 }),
      ),
    );
    renderWithProviders(<AccountSection />);

    await fillPassword();

    expect(await screen.findByText("Your password is managed by Google.")).toBeInTheDocument();
  });

  it("deletes the account behind a confirm, then signs out and redirects to /login", async () => {
    let deleted = false;
    server.use(
      http.delete(`${API}/users/me`, () => {
        deleted = true;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithProviders(<AccountSection />);

    await userEvent.click(await screen.findByRole("button", { name: "Delete account" }));
    // The confirm dialog's own destructive button.
    await userEvent.click(await screen.findByRole("button", { name: "Delete my account" }));

    await waitFor(() => expect(deleted).toBe(true));
    await waitFor(() => expect(navigation.pathname).toBe("/login"));
  });
});
