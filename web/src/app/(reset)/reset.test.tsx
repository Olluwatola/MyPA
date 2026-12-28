import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import { renderWithProviders } from "@/test/render";
import { API, server } from "@/test/server";
import ForgotPasswordPage from "./forgot-password/page";
import ResetPasswordPage from "./reset-password/page";

beforeEach(() => {
  server.use(http.post(`${API}/refresh`, () => HttpResponse.json({ detail: "Invalid" }, { status: 401 })));
});

describe("password reset", () => {
  it("says the same thing whether or not the address has an account", async () => {
    let sent: unknown;
    server.use(
      http.post(`${API}/password-reset/request`, async ({ request }) => {
        sent = await request.json();
        return HttpResponse.json({ status: "accepted" }, { status: 202 });
      }),
    );
    renderWithProviders(<ForgotPasswordPage />);

    await userEvent.type(screen.getByLabelText("Email"), "ada@example.com");
    await userEvent.click(screen.getByText("Send the link"));

    expect(await screen.findByRole("status")).toHaveTextContent("If that email has an account");
    expect(sent).toEqual({ email: "ada@example.com" });
  });

  it("sends the token from the link and then offers sign in", async () => {
    window.location.hash = "token=abc";
    let sent: unknown;
    server.use(
      http.post(`${API}/password-reset/confirm`, async ({ request }) => {
        sent = await request.json();
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithProviders(<ResetPasswordPage />);

    await userEvent.type(screen.getByLabelText("New password"), "brand-new-pass");
    await userEvent.click(screen.getByText("Change password"));

    expect(await screen.findByRole("status")).toHaveTextContent("Your password is changed");
    expect(sent).toEqual({ token: "abc", new_password: "brand-new-pass" });
  });

  it("offers a new link when this one is used or expired", async () => {
    server.use(
      http.post(`${API}/password-reset/confirm`, () => HttpResponse.json({ detail: "no" }, { status: 400 })),
    );
    renderWithProviders(<ResetPasswordPage />);

    await userEvent.type(screen.getByLabelText("New password"), "brand-new-pass");
    await userEvent.click(screen.getByText("Change password"));

    expect(await screen.findByText("Send a new one")).toHaveAttribute("href", "/forgot-password");
  });
});
