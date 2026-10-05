/**
 * Leaves the app for another site (an OAuth consent screen). Its own module so tests can mock
 * it — jsdom can't navigate, and `window.location` can't be stubbed.
 */
export function leaveAppFor(url: string): void {
  window.location.assign(url);
}
