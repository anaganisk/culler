// Numbers and sizes the way a person writes them.

const whole = new Intl.NumberFormat("en-US");
const short = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });

/** 1240 -> "1,240" */
export function number(n) {
  return whole.format(n);
}

/** (1, "file") -> "1 file", (1240, "file") -> "1,240 files" */
export function count(n, one, many = `${one}s`) {
  return `${number(n)} ${n === 1 ? one : many}`;
}

/** 21400000000 -> "21.4 GB". A GB is 1000 MB, as in the Mac's Finder and on the box of a drive. */
export function size(bytes) {
  if (bytes === 0) return "0 KB";
  const kb = Math.max(Math.round(bytes / 1e3), 1);
  if (kb < 1000) return `${number(kb)} KB`;
  const mb = rounded(bytes / 1e6);
  return mb < 1000 ? `${short.format(mb)} MB` : `${short.format(rounded(bytes / 1e9))} GB`;
}

/** With one decimal below 100, then without. */
function rounded(n) {
  return n < 99.95 ? Math.round(n * 10) / 10 : Math.round(n);
}

/** The last part of a path. A whole drive has none, and goes by its path. */
export function folderName(path) {
  const parts = path.startsWith("/") ? path.split("/") : path.split(/[\\/]/);
  return parts.filter(Boolean).at(-1) ?? path;
}
