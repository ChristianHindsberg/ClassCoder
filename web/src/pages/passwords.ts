/** Pure helpers for the password pages (Account, reset link). */

export const MIN_PASSWORD = 8;
export const MAX_PASSWORD = 200;

/** Why a new password cannot be used, or null. Same limits as the API (routes/auth.py). */
export function newPasswordProblem(password: string, repeat: string): string | null {
  if (password.length < MIN_PASSWORD) return `Choose a password with at least ${MIN_PASSWORD} characters.`;
  if (password.length > MAX_PASSWORD) return `A password can have at most ${MAX_PASSWORD} characters.`;
  if (password !== repeat) return "The two passwords are not the same.";
  return null;
}

export const RESET_LINK_INVALID =
  "This reset link is not valid, was already used or has expired. Ask your professor for a new one.";

/**
 * What the reset page says for a failed request, by HTTP status. "open" is the GET that checks
 * the link, "submit" is the POST that sets the password.
 */
export function resetErrorText(status: number | null, serverMessage: string, stage: "open" | "submit"): string {
  if (status === 404) return RESET_LINK_INVALID;
  if (status === 409) return "This reset link was just used in another tab or request. Try logging in with the new password.";
  if (status === 422) return `Choose a password with ${MIN_PASSWORD} to ${MAX_PASSWORD} characters.`;
  if (status === 429) return serverMessage || "Too many attempts. Wait a while and try again.";
  if (status === 0) return "Cannot reach the server. Check your connection and try again.";
  return stage === "open" ? `The reset link could not be checked: ${serverMessage}` : serverMessage;
}

/** After these the link can never work again, so the form is not shown any more. */
export function resetLinkIsDead(status: number | null): boolean {
  return status === 404 || status === 409;
}

/** What the Account page says for a failed password change. */
export function changePasswordErrorText(status: number | null, serverMessage: string): string {
  if (status === 401) return "The current password is wrong.";
  if (status === 422) return `Choose a new password with ${MIN_PASSWORD} to ${MAX_PASSWORD} characters.`;
  if (status === 429) return serverMessage || "Too many wrong passwords. Wait a while and try again.";
  if (status === 0) return "Cannot reach the server. Check your connection and try again.";
  return serverMessage;
}
