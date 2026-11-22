/** Validate a timezone-aware ISO-8601 instant on the UTC timeline. */
export function isUtcIso8601Timestamp(value: string): boolean {
  if (value.length === 0 || value.length > 64) return false;
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|\+00(?::?00)?)$/u.exec(value);
  if (!match) return false;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = Number(match[6]);
  if (year === 0) return false;
  // Reconstruct the written fields rather than relying on Date.parse, whose
  // accepted ISO spellings differ between JavaScript engines.
  const instant = new Date(0);
  instant.setUTCFullYear(year, month - 1, day);
  instant.setUTCHours(hour, minute, second, 0);
  return instant.getUTCFullYear() === year
    && instant.getUTCMonth() + 1 === month
    && instant.getUTCDate() === day
    && instant.getUTCHours() === hour
    && instant.getUTCMinutes() === minute
    && instant.getUTCSeconds() === second;
}
