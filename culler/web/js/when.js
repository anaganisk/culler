// The camera's own clock. `taken_at` is text, "2024-11-02 07:42:13.250", the time on the wall
// where the photo was taken. It is never passed through a time zone, so a browser anywhere
// shows what the camera wrote. Dates are worked out in UTC only to count days and seconds.

const TAKEN = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?$/;
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WORDS = ["two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"];

/** "2024-11-02 07:42:13.250" -> {year, month, day, hour, minute, second, ms}; else null. */
export function parseTaken(text) {
  const found = typeof text === "string" ? TAKEN.exec(text.trim()) : null;
  if (!found) return null;
  const [year, month, day, hour, minute, second] = found.slice(1, 7).map(Number);
  const ms = found[7] ? Number(found[7].slice(0, 3).padEnd(3, "0")) : 0;
  const real = new Date(Date.UTC(year, month - 1, day));
  const fits =
    month >= 1 && month <= 12 && day >= 1 && real.getUTCDate() === day && hour < 24 && minute < 60 && second < 60;
  return fits ? { year, month, day, hour, minute, second, ms } : null;
}

const two = (n) => String(n).padStart(2, "0");
const hour12 = (t) => t.hour % 12 || 12;
const ampm = (t) => (t.hour < 12 ? "am" : "pm");

/** "7:42am" */
export function clock(t) {
  return `${hour12(t)}:${two(t.minute)}${ampm(t)}`;
}

/** "7:42:13am" */
export function clockSeconds(t) {
  return `${hour12(t)}:${two(t.minute)}:${two(t.second)}${ampm(t)}`;
}

/** "Saturday, 2 Nov", with the year (" 2019") when it isn't `thisYear`. */
export function dayName(t, thisYear) {
  const weekday = DAYS[new Date(Date.UTC(t.year, t.month - 1, t.day)).getUTCDay()];
  const year = t.year === thisYear ? "" : ` ${t.year}`;
  return `${weekday}, ${t.day} ${MONTHS[t.month - 1]}${year}`;
}

/** "morning" (5 to 11), "afternoon" (12 to 16), "evening" (17 to 20), "night" (21 to 4). */
export function partOfDay(t) {
  if (t.hour >= 5 && t.hour < 12) return "morning";
  if (t.hour >= 12 && t.hour < 17) return "afternoon";
  if (t.hour >= 17 && t.hour < 21) return "evening";
  return "night";
}

/** 2 -> "two", (3, true) -> "Three", 10 -> "ten", 11 -> "11". */
export function countWord(n, capital = false) {
  const word = n >= 2 && n <= 10 ? WORDS[n - 2] : String(n);
  return capital ? word[0].toUpperCase() + word.slice(1) : word;
}

const seconds = (t) => Date.UTC(t.year, t.month - 1, t.day, t.hour, t.minute, t.second) / 1000 + t.ms / 1000;

/** `n` rounded, but never past its band ("59 seconds", not "60 seconds"). */
const unit = (n, one, top) => {
  const whole = Math.min(Math.max(Math.round(n), 1), top);
  return `${whole} ${one}${whole === 1 ? "" : "s"}`;
};

/**
 * From the first to the last known time of a pile ("taken_at" texts, or parsed times):
 * "in under a second", "in 14 seconds", "over 3 minutes", "over 2 hours", "over 3 days".
 * Null with fewer than two known times.
 */
export function spanWords(times) {
  const known = times.map((t) => (typeof t === "string" ? parseTaken(t) : t)).filter(Boolean);
  if (known.length < 2) return null;
  const at = known.map(seconds);
  const s = Math.max(...at) - Math.min(...at);
  if (s < 1) return "in under a second";
  if (s < 2) return "in just over a second";
  if (s < 60) return `in ${unit(s, "second", 59)}`;
  if (s < 3600) return `over ${unit(s / 60, "minute", 59)}`;
  if (s < 86400) return `over ${unit(s / 3600, "hour", 23)}`;
  return `over ${unit(s / 86400, "day", Infinity)}`;
}
