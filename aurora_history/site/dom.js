/* Shared DOM and text helpers for the history page: element builders and the
   formatting of times, counts and labels. Imports nothing. */
export const $ = (id) => document.getElementById(id);

export function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

export function button(cls, text, onClick) {
  const node = el("button", cls, text);
  node.type = "button";
  if (onClick) node.addEventListener("click", onClick);
  return node;
}

export function sep(parent) {
  parent.append(" · ");
}

export function esc(value) {
  return window.CSS && CSS.escape ? CSS.escape(value) : String(value).replace(/["\\]/g, "\\$&");
}

export function iso(epoch) {
  return new Date(epoch * 1000).toISOString();
}
export function hms(epoch) {
  return epoch == null ? "time not recorded" : iso(epoch).slice(11, 19);
}
export function hm(epoch) {
  return epoch == null ? "—" : iso(epoch).slice(11, 16);
}
export function day(epoch) {
  return iso(epoch).slice(0, 10);
}
export function stamp(epoch) {
  return epoch == null ? "time not recorded" : `${day(epoch)} ${hms(epoch)} UTC`;
}
export function span(a, b) {
  if (a == null && b == null) return "times not recorded";
  if (a == null || b == null) return stamp(a == null ? b : a);
  if (day(a) === day(b)) return `${day(a)} ${hms(a)}–${hms(b)} UTC`;
  return `${stamp(a)} – ${stamp(b)}`;
}
export function duration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return s % 60 ? `${m} min ${s % 60} s` : `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
  const d = Math.floor(h / 24);
  return h % 24 ? `${d} d ${h % 24} h` : `${d} d`;
}
export function count(n) {
  return Number(n).toLocaleString("en-US");
}
export function plural(n, one, many) {
  return `${count(n)} ${n === 1 ? one : many}`;
}
export function clip(text, n) {
  const value = String(text);
  return value.length > n ? value.slice(0, n - 1) + "…" : value;
}
export const ENDINGS = { declared: "Declared ending", harness: "Harness ending", unknown: "Ending unknown" };
export function ending(life) {
  if (!life) return "";
  if (life.ending_label == null) return "No tombstone yet";
  return ENDINGS[life.ending_kind] || "Ending unknown";
}
export function lifeName(ordinal) {
  return ordinal == null ? "Life" : `Life ${ordinal}`;
}
export function cursorIx(cursor) {
  return cursor ? Number(String(cursor).split(".")[0]) : null;
}

export const stream = $("stream");
export const tree = $("tree");
export const main = $("main");
