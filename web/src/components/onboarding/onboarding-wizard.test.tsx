import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";

import OnboardingPage from "@/app/onboarding/page";
import { leaveAppFor } from "@/lib/browser";
import { ONBOARDING_POLL_MS, TELEGRAM_LINK_TTL_MS, TELEGRAM_POLL_MS } from "@/lib/onboarding/queries";
import { navigation } from "@/test/navigation-mock";
import {
  GOOGLE_AUTHORIZE_URL,
  googleConnected,
  onboardingDb,
  sent,
  serveOnboarding,
  setStatus,
} from "@/test/onboarding-server";
import { renderWithProviders } from "@/test/render";
import { API, server } from "@/test/server";
import { FINISH_MOMENT_MS } from "./finish-moment";

vi.mock("@/lib/browser", () => ({ leaveAppFor: vi.fn() }));

const SUGGESTIONS = [
  { title: "Close the seed round", description: "Investor meetings all month", horizon: "short_term" as const },
  { title: "Hire a designer" },
];

function openWizard(search = "") {
  navigation.pathname = "/onboarding";
  navigation.search = search;
  return renderWithProviders(<OnboardingPage />);
}

const heading = (name: string | RegExp) => screen.findByRole("heading", { level: 1, name });

/** Polling tests jump the clock instead of waiting seconds; promises and MSW still run in real time. */
function useFastClock() {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
}

async function advance(ms: number) {
  await act(() => vi.advanceTimersByTimeAsync(ms));
}

const desktopMatchMedia = window.matchMedia;

/** setup.ts renders the desktop layout; this switches one test to a phone. */
function usePhoneLayout() {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }) as unknown as MediaQueryList;
}

afterEach(() => {
  vi.useRealTimers();
  window.matchMedia = desktopMatchMedia;
});

describe("Onboarding wizard — Google step", () => {
  it("opens at step 1 for a new user and sends them to Google's consent screen", async () => {
    serveOnboarding();
    openWizard();

    await heading("Connect your email and calendar.");
    expect(screen.getByRole("group", { name: "Step 1 of 4: Connect email and calendar" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /skip/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Back" })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Connect Google" }));

    await waitFor(() => expect(leaveAppFor).toHaveBeenCalledWith(GOOGLE_AUTHORIZE_URL));
    expect(sent("GET /integrations/google/connect")).toEqual(["?return_to=onboarding"]);
  });

  it("can't be skipped: ?step=goals still shows Google until it's connected", async () => {
    serveOnboarding();
    openWizard("step=goals");

    await heading("Connect your email and calendar.");
  });

  it("explains a cancelled consent screen, then cleans the URL", async () => {
    serveOnboarding();
    openWizard("step=google&integration_error=denied&provider=google");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Google wasn't connected. MyPA needs your email and calendar to get started.",
    );
    await waitFor(() => expect(navigation.replace).toHaveBeenCalledWith("/onboarding?step=google"));
    // Still shown after the URL is cleaned.
    expect(screen.getByRole("alert")).toBeInTheDocument();
  });

  it("moves on to Telegram after Google connects, and says so", async () => {
    serveOnboarding({ integrations: googleConnected(), status: "pending" });
    openWizard("step=telegram&connected=google");

    await heading("Chat with MyPA on Telegram.");
    expect(screen.getByText("Google connected")).toBeInTheDocument(); // the live region
    expect(screen.getByText("Reading your recent email and upcoming calendar…")).toBeInTheDocument();
    await waitFor(() => expect(navigation.replace).toHaveBeenCalledWith("/onboarding?step=telegram"));
  });

  it("shows who is connected when returning to step 1", async () => {
    serveOnboarding({ integrations: googleConnected() });
    openWizard("step=google");

    expect(await screen.findByText("Connected as ada@example.com")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(navigation.push).toHaveBeenCalledWith("/onboarding?step=telegram");
  });
});

describe("Onboarding wizard — Telegram step", () => {
  it("shows a QR code on a computer and notices when Start is pressed", async () => {
    const user = useFastClock();
    serveOnboarding({ integrations: googleConnected() });
    openWizard("step=telegram");

    expect(await screen.findByRole("img", { name: /QR code/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Or open Telegram on this computer" })).toHaveAttribute(
      "href",
      "https://t.me/MyPABot?start=token-1",
    );
    expect(screen.getByText("Waiting for you to press Start in Telegram…")).toBeInTheDocument();

    onboardingDb.integrations = { ...googleConnected(), telegram: { connected: true, linked_at: "2026-10-04T09:05:00Z" } };
    await advance(TELEGRAM_POLL_MS);

    expect(await screen.findByText("Telegram connected", { selector: "span" })).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: /QR code/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Continue" }));
    expect(navigation.push).toHaveBeenCalledWith("/onboarding?step=notion");
  });

  it("stays on Telegram to confirm the link when the wizard was opened without ?step=", async () => {
    useFastClock();
    serveOnboarding({ integrations: googleConnected() });
    openWizard();

    await heading("Chat with MyPA on Telegram.");
    await waitFor(() => expect(navigation.replace).toHaveBeenCalledWith("/onboarding?step=telegram"));

    onboardingDb.integrations = { ...googleConnected(), telegram: { connected: true, linked_at: "2026-10-04T09:05:00Z" } };
    await advance(TELEGRAM_POLL_MS);

    expect(await screen.findByText("Telegram connected", { selector: "span" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Chat with MyPA on Telegram." })).toBeInTheDocument();
  });

  it("shows a button (no QR code) on a phone", async () => {
    usePhoneLayout();
    serveOnboarding({ integrations: googleConnected() });
    openWizard("step=telegram");

    const button = await screen.findByRole("link", { name: "Connect Telegram" });
    expect(button).toHaveAttribute("href", "https://t.me/MyPABot?start=token-1");
    expect(screen.queryByRole("img", { name: /QR code/ })).not.toBeInTheDocument();
    expect(screen.queryByText("Waiting for you to press Start in Telegram…")).not.toBeInTheDocument();
  });

  // On a phone, so nothing polls while the clock jumps 15 minutes (on a computer that would be
  // ~300 status requests).
  it("offers a new code once the link expires", async () => {
    usePhoneLayout();
    const user = useFastClock();
    serveOnboarding({ integrations: googleConnected() });
    openWizard("step=telegram");
    await screen.findByRole("link", { name: "Connect Telegram" });

    await advance(TELEGRAM_LINK_TTL_MS);

    expect(await screen.findByText("This code expired.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Connect Telegram" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Get a new code" }));
    expect(await screen.findByRole("link", { name: "Connect Telegram" })).toHaveAttribute(
      "href",
      "https://t.me/MyPABot?start=token-2",
    );
  });

  it("can be skipped", async () => {
    serveOnboarding({ integrations: googleConnected() });
    openWizard("step=telegram");

    await userEvent.click(await screen.findByRole("button", { name: "Skip for now" }));
    expect(navigation.push).toHaveBeenCalledWith("/onboarding?step=notion");
  });
});

describe("Onboarding wizard — Notion step", () => {
  it("says how many pages MyPA can read and can disconnect", async () => {
    serveOnboarding({
      integrations: { ...googleConnected(), notion: { connected: true, workspace_name: "Ada's", shared_page_count: 7, needs_reconnect: false } },
    });
    openWizard("step=notion");

    expect(
      await screen.findByText(/MyPA can now read 7 pages — the ones you picked and the pages inside them\./),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));

    await waitFor(() => expect(sent("DELETE /integrations/notion")).toHaveLength(1));
    expect(await screen.findByRole("button", { name: "Connect Notion" })).toBeInTheDocument();
  });
});

describe("Onboarding wizard — goals step", () => {
  it("waits while the inbox is read, then shows the suggestions", async () => {
    useFastClock();
    serveOnboarding({ integrations: googleConnected(), status: "pending" });
    openWizard("step=goals");

    expect(await screen.findByText("This can take a few minutes. You can leave this page — we'll keep going.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Finish" })).not.toBeInTheDocument();

    setStatus("ready", SUGGESTIONS);
    await advance(ONBOARDING_POLL_MS);

    expect(await screen.findByRole("checkbox", { name: /Close the seed round/ })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Hire a designer/ })).not.toBeChecked();
    expect(screen.getByText("Your suggested goals are ready")).toBeInTheDocument(); // the live region
  });

  it("offers Try again when the inbox read failed", async () => {
    serveOnboarding({ integrations: googleConnected(), status: "not_started" });
    openWizard("step=goals");

    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong reading your inbox.");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(sent("POST /onboarding/run")).toHaveLength(1));
    expect(await screen.findByText("Reading your recent email and upcoming calendar…")).toBeInTheDocument();
  });

  it("finishes with the ticked suggestions and typed goals, then plays the finish moment", async () => {
    const user = useFastClock();
    serveOnboarding({ integrations: googleConnected(), status: "ready", suggestions: SUGGESTIONS, emailGoalCount: 2 });
    openWizard("step=goals");

    expect(
      await screen.findByText("We already added 2 goals from your email. You'll find them on the Goals page."),
    ).toBeInTheDocument();
    expect(sent("GET /goals")).toEqual(["?source=email&items_per_page=1"]);

    await user.click(screen.getByRole("checkbox", { name: /Hire a designer/ }));
    await user.type(screen.getByRole("textbox", { name: "Your goal 1" }), "Run a half marathon");
    await user.click(screen.getByRole("button", { name: "Add another" }));
    await user.type(screen.getByRole("textbox", { name: "Your goal 2" }), "   ");
    await user.click(screen.getByRole("button", { name: "Finish" }));

    expect(await screen.findByText("You're set.")).toBeInTheDocument();
    expect(sent("POST /onboarding/goals")).toEqual([
      { checked_suggestions: [{ title: "Hire a designer" }], additional_goals: [{ title: "Run a half marathon" }] },
    ]);
    // The session isn't told until the moment has played.
    expect(navigation.replace).not.toHaveBeenCalledWith("/chat");

    await advance(FINISH_MOMENT_MS);

    await waitFor(() => expect(navigation.replace).toHaveBeenCalledWith("/chat"));
  });

  it("can enter the app while the inbox is still being read, leaving synthesis running", async () => {
    const user = useFastClock();
    serveOnboarding({ integrations: googleConnected(), status: "pending" });
    openWizard("step=goals");

    await user.click(await screen.findByRole("button", { name: "I'll finish this later" }));

    expect(await screen.findByText("You're set.")).toBeInTheDocument();
    // Enters via /proceed — synthesis keeps running, nothing is confirmed.
    expect(sent("POST /onboarding/proceed")).toEqual([null]);
    expect(sent("POST /onboarding/goals")).toEqual([]);
    await advance(FINISH_MOMENT_MS);
    await waitFor(() => expect(navigation.replace).toHaveBeenCalledWith("/chat"));
  });

  it("doesn't mention email goals when there are none", async () => {
    serveOnboarding({ integrations: googleConnected(), status: "ready", suggestions: SUGGESTIONS });
    openWizard("step=goals");

    await screen.findByRole("checkbox", { name: /Close the seed round/ });
    expect(screen.queryByText(/We already added/)).not.toBeInTheDocument();
  });

  it("keeps the form and shows the error inline when finishing fails", async () => {
    serveOnboarding({ integrations: googleConnected(), status: "ready", suggestions: SUGGESTIONS });
    server.use(
      http.post(`${API}/onboarding/goals`, () =>
        HttpResponse.json({ detail: "Onboarding is already finished." }, { status: 400 }),
      ),
    );
    openWizard("step=goals");

    const checkbox = await screen.findByRole("checkbox", { name: /Close the seed round/ });
    await userEvent.click(checkbox);
    await userEvent.click(screen.getByRole("button", { name: "Finish" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Onboarding is already finished.");
    expect(checkbox).toBeChecked();
    expect(screen.queryByText("You're set.")).not.toBeInTheDocument();
  });
});
