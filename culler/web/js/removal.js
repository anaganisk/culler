// The pieces the removal dialogs share: whether what was typed confirms, the photos that didn't
// move grouped by why, and a batch's title. No requests; no elements but the reasons list.

import { el } from "./dom.js";
import { count as counted, number } from "./text.js";
import { clock } from "./when.js";

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/**
 * H6: whether `text` is the digits of `count`, once commas and spaces (no-break ones too) are
 * left out ("1,240" for 1240). Not tabs or new lines. Only the digits 0 to 9; never for no
 * photos.
 */
export function typedCount(text, count) {
  const digits = text.replace(/[, \u00a0]/g, "");
  return count > 0 && /^[0-9]+$/.test(digits) && digits === String(count);
}

/** H11: whether `text` is "empty", in any case, with spaces around it or not. */
export function typedEmpty(text) {
  return text.trim().toLowerCase() === "empty";
}

/**
 * H9: `items` ({name, reason}) by reason, in the order each reason first comes: how many, the
 * first `perReason` names, how many more have names, and how many photos without a name
 * (photos Culler no longer knows), counted once.
 */
export function groupReasons(items, perReason = 5) {
  const groups = new Map();
  for (const { name, reason } of items) {
    const group = groups.get(reason) ?? { reason, count: 0, names: [], more: 0, unknown: 0 };
    groups.set(reason, group);
    group.count += 1;
    if (name == null) group.unknown += 1;
    else if (group.names.length < perReason) group.names.push(name);
    else group.more += 1;
  }
  return [...groups.values()];
}

/**
 * Sketch P's list: "{reason} ({n})", then its names, "and {n} more", then "{n} photos Culler no
 * longer knows" when some have no name. Text only.
 */
export function reasonsList(groups) {
  const items = groups.map(({ reason, count, names, more, unknown = 0 }) => {
    const shown = names.join(", ") + (more ? ` and ${number(more)} more` : "");
    return el(
      "li",
      { class: "reason" },
      el("p", { class: "reason-why" }, `${reason} (${number(count)})`),
      names.length > 0 && el("p", { class: "reason-names" }, shown),
      unknown > 0 &&
        el("p", { class: "reason-names" }, `${counted(unknown, "photo")} Culler no longer knows`),
    );
  });
  return el("ul", { class: "reasons" }, ...items);
}

/**
 * H2: "Thu 18 Dec, 3:42pm", the computer's own time of `createdAt` (a Unix time); the year
 * only when it isn't that of `now` ("Wed 17 Dec 2025, 9:10am").
 */
export function batchTitle(createdAt, now) {
  const at = new Date(createdAt * 1000);
  const year = at.getFullYear() === now.getFullYear() ? "" : ` ${at.getFullYear()}`;
  const day = `${DAYS[at.getDay()]} ${at.getDate()} ${MONTHS[at.getMonth()]}${year}`;
  return `${day}, ${clock({ hour: at.getHours(), minute: at.getMinutes() })}`;
}
