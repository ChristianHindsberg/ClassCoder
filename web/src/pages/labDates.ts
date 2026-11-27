/** Converting between the API's ISO dates and the value of an <input type="datetime-local"> (local time). */

/** "2026-11-22T14:05:00+00:00" -> "2026-11-22T15:05" in a UTC+1 browser; "" for none or a bad date. */
export function toDateInputValue(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (value: number) => String(value).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/** The input's local time as an ISO date for the API; null when the field is empty (no due date). */
export function fromDateInputValue(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}
