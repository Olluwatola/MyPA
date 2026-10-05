import type { FullConfig } from "@playwright/test";

/**
 * `next dev` compiles each route on its first request. Request the routes the specs visit once
 * up front, so the first test doesn't spend its expect timeouts waiting for a compile.
 */
export default async function globalSetup(config: FullConfig) {
  const baseURL = config.projects[0].use.baseURL;
  for (const route of ["/chat", "/onboarding", "/login"]) {
    await fetch(`${baseURL}${route}`);
  }
}
