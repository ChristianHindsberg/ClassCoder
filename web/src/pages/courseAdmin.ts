/** Pure helpers for the course page's admin tools (kept apart so they can be tested without React). */
import { errorReason, type InviteListItem } from "../api";

export type InviteStatus = "accepted" | "revoked" | "pending";

/** An invite is accepted (used once), revoked (taken back by a professor), or still pending. */
export function inviteStatus(invite: Pick<InviteListItem, "accepted" | "revoked">): InviteStatus {
  if (invite.accepted) return "accepted";
  if (invite.revoked) return "revoked";
  return "pending";
}

export const INVITE_STATUS_LABELS: Record<InviteStatus, string> = {
  accepted: "Accepted",
  revoked: "Revoked",
  pending: "Pending",
};

/** Pending first (they need action), then accepted, then revoked; the server's order within each. */
export function sortInvites<T extends Pick<InviteListItem, "accepted" | "revoked">>(invites: T[]): T[] {
  const rank: Record<InviteStatus, number> = { pending: 0, accepted: 1, revoked: 2 };
  return invites
    .map((invite, index) => ({ invite, index }))
    .sort((a, b) => rank[inviteStatus(a.invite)] - rank[inviteStatus(b.invite)] || a.index - b.index)
    .map((item) => item.invite);
}

/** The full link to send to a student: the site's origin plus the path the API returned. */
export function fullLink(origin: string, path: string): string {
  return `${origin.replace(/\/+$/, "")}/${path.replace(/^\/+/, "")}`;
}

export const RESET_NOT_ALLOWED_FALLBACK =
  "This account belongs to a professor or admin. Reset its password with the admin command line on the server.";

/**
 * What to show when making a reset link failed. 403 reset_not_allowed (the target is a professor
 * or admin) shows the server's message, which says to use the admin CLI; null for other errors.
 */
export function resetNotAllowedMessage(problem: unknown): string | null {
  if (errorReason(problem) !== "reset_not_allowed") return null;
  const message = (problem as { message?: unknown }).message;
  return typeof message === "string" && message.trim() && message !== "reset_not_allowed" ? message : RESET_NOT_ALLOWED_FALLBACK;
}
