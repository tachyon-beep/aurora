/* Page-wide keys: Alt+Up/Down and Alt+Shift+Up/Down, Escape, and Keyboard help. */
import { $, main } from "./dom.js";
import { fitLayout, S } from "./app.js";
import { stepLife, stepTurn } from "./header.js";
import { closeInspector } from "./inspector.js";
import { dismissPreview } from "./preview.js";
export function toggleHelp(open) {
  const help = $("help");
  const show = open === undefined ? help.hidden : open;
  help.hidden = !show;
  $("keyhelp").setAttribute("aria-expanded", show ? "true" : "false");
  if (show) $("help-title").focus();
  else $("keyhelp").focus();
}

/* Escape closes the innermost thing first: an open preview (focus stays where it is),
   then this help, the shown navigator, then the inspector. Focus returns to the
   inspector's opener only when it was inside the inspector; otherwise it stays put. */
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (dismissPreview()) {
      event.preventDefault();
    } else if (!$("help").hidden) {
      toggleHelp(false);
      event.preventDefault();
    } else if (main.classList.contains("navshown")) {
      main.classList.remove("navshown");
      fitLayout();
      $("navstrip").focus();
    } else if (!$("insp").hidden) {
      const active = document.activeElement;
      const inside = !active || active === document.body || $("insp").contains(active);
      closeInspector(inside ? undefined : { keepFocus: true });
    }
    return;
  }
  if (!event.altKey || event.ctrlKey || event.metaKey) return;
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  if (S.view === "overview") return;
  const target = event.target;
  if (target && target.closest && target.closest("input, textarea, select, [contenteditable]")) return;
  event.preventDefault();
  const dir = event.key === "ArrowDown" ? 1 : -1;
  if (event.shiftKey) stepLife(dir);
  else stepTurn(dir);
});
