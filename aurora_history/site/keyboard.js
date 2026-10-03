/* Page-wide keys: Alt+Up/Down and Alt+Shift+Up/Down, Escape, and Keyboard help. */
import { $, main } from "./dom.js";
import { closeInspector, fitLayout } from "./app.js";
import { stepLife, stepTurn } from "./header.js";
export function toggleHelp(open) {
  const help = $("help");
  const show = open === undefined ? help.hidden : open;
  help.hidden = !show;
  $("keyhelp").setAttribute("aria-expanded", show ? "true" : "false");
  if (show) $("help-title").focus();
  else $("keyhelp").focus();
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (!$("help").hidden) {
      toggleHelp(false);
      event.preventDefault();
    } else if (main.classList.contains("navshown")) {
      main.classList.remove("navshown");
      fitLayout();
      $("navstrip").focus();
    } else if (!$("insp").hidden && $("insp").contains(document.activeElement)) {
      closeInspector();
    }
    return;
  }
  if (!event.altKey || event.ctrlKey || event.metaKey) return;
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  const target = event.target;
  if (target && target.closest && target.closest("input, textarea, select, [contenteditable]")) return;
  event.preventDefault();
  const dir = event.key === "ArrowDown" ? 1 : -1;
  if (event.shiftKey) stepLife(dir);
  else stepTurn(dir);
});
