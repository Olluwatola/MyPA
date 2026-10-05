import { expect, test } from "@playwright/test";

import { GOOGLE_CONSENT_URL, integrations, mockApi } from "./mock-api";

const SUGGESTIONS = [
  { title: "Close the seed round", description: "Investor meetings all month", horizon: "short_term" },
  { title: "Hire a designer" },
];

test("a new user starts at step 1, and Connect Google leaves for Google's consent screen", async ({ page }) => {
  await mockApi(page);

  await page.goto("/chat");

  await expect(page.getByRole("heading", { level: 1, name: "Connect your email and calendar." })).toBeVisible();
  await expect(page).toHaveURL(/\/onboarding\?step=google$/);
  await expect(page.getByText("Step 1 of 4")).toBeVisible();

  await page.getByRole("button", { name: "Connect Google" }).click();

  await expect(page).toHaveURL(GOOGLE_CONSENT_URL);
});

test("back from Google: skip Telegram and Notion, wait for suggestions, finish", async ({ page }) => {
  const state = await mockApi(page, {
    integrations: integrations.google(),
    status: { onboarding_status: "pending", onboarding_suggested_goals: null },
  });

  await page.goto("/onboarding?step=telegram&connected=google");

  await expect(page.getByRole("heading", { level: 1, name: "Chat with MyPA on Telegram." })).toBeVisible();
  await expect(page).toHaveURL(/\/onboarding\?step=telegram$/); // one-time params cleaned
  await page.getByRole("button", { name: "Skip for now" }).click();

  await expect(page.getByRole("heading", { level: 1, name: "Bring in your Notion pages." })).toBeVisible();
  await page.getByRole("button", { name: "Skip for now" }).click();

  await expect(page.getByRole("heading", { level: 1, name: "What are you working toward?" })).toBeVisible();
  await expect(page.getByText("This can take a few minutes.", { exact: false })).toBeVisible();

  // The inbox read finishes; the wizard notices on its next 5s check.
  state.status = { onboarding_status: "ready", onboarding_suggested_goals: SUGGESTIONS };
  await page.getByRole("checkbox", { name: /Hire a designer/ }).click();
  await page.getByRole("textbox", { name: "Your goal 1" }).fill("Run a half marathon");
  await page.getByRole("button", { name: "Finish" }).click();

  await expect(page.getByText("You're set.")).toBeVisible();
  await expect(page).toHaveURL(/\/chat$/);
  await expect(page.getByText("Nothing yet.")).toBeVisible();
  expect(state.submitted).toEqual([
    { checked_suggestions: [{ title: "Hire a designer" }], additional_goals: [{ title: "Run a half marathon" }] },
  ]);
});

test("the goals step can be skipped while the inbox is still being read", async ({ page }) => {
  const state = await mockApi(page, {
    integrations: integrations.google(),
    status: { onboarding_status: "pending", onboarding_suggested_goals: null },
  });

  await page.goto("/onboarding?step=goals");
  await page.getByRole("button", { name: "Skip for now — I'll add goals later" }).click();

  await expect(page).toHaveURL(/\/chat$/);
  expect(state.submitted).toEqual([{ checked_suggestions: [], additional_goals: [] }]);
});

test("a refresh keeps the current step", async ({ page }) => {
  await mockApi(page, { integrations: integrations.google() });

  await page.goto("/onboarding?step=telegram");
  await page.getByRole("button", { name: "Skip for now" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Bring in your Notion pages." })).toBeVisible();

  await page.reload();

  await expect(page.getByRole("heading", { level: 1, name: "Bring in your Notion pages." })).toBeVisible();
  await expect(page.getByText("Step 3 of 4")).toBeVisible();
  await page.getByRole("button", { name: "Back" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Chat with MyPA on Telegram." })).toBeVisible();
});
