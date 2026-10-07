const reactions = [
  ["thumbsup", "👍", "Like"],
  ["heart", "❤️", "Love"],
  ["thinking", "🤔", "Thoughtful"],
  ["surprised", "😮", "Surprised"],
];

const root = document.getElementById("pub-feedback");

if (root && root.dataset.feedbackInitialized !== "true") {
  const endpoint = root.dataset.feedbackEndpoint || "";
  if (/^\/api\/outputs\/[a-f0-9]{64}\/feedback$/.test(endpoint)) {
    root.dataset.feedbackInitialized = "true";

    const views = document.createElement("p");
    views.dataset.feedbackViews = "";
    views.textContent = "Loading views…";

    const buttons = document.createElement("div");
    buttons.className = "pub-feedback-reactions";
    buttons.setAttribute("role", "group");
    buttons.setAttribute("aria-label", "React to this publication");

    const status = document.createElement("p");
    status.className = "pub-feedback-status";
    status.dataset.feedbackStatus = "";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");
    status.setAttribute("aria-atomic", "true");
    status.textContent = "Loading publication feedback…";

    const controls = new Map();
    for (const [key, emoji, label] of reactions) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "pub-feedback-reaction";
      button.dataset.reaction = key;
      button.setAttribute("aria-label", `${label}: 0 reactions`);
      button.disabled = true;

      const icon = document.createElement("span");
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = emoji;
      const count = document.createElement("span");
      count.className = "pub-feedback-count";
      count.textContent = "0";
      count.setAttribute("aria-hidden", "true");
      button.append(icon, " ", count);
      buttons.append(button);
      controls.set(key, {button, count, label});
    }
    root.replaceChildren(views, buttons, status);

    function displayCounts(value, reaction = null) {
      const validCount = (count) => Number.isSafeInteger(count) && count >= 0;
      if (!value || !validCount(value.views) || !value.reacts ||
          !reactions.every(([key]) => validCount(value.reacts[key]))) {
        throw new Error("Invalid feedback counts");
      }
      views.textContent = `${value.views} ${value.views === 1 ? "view" : "views"}`;
      for (const [key, {button, count, label}] of controls) {
        const number = value.reacts[key];
        count.textContent = String(number);
        button.setAttribute("aria-label", `${label}: ${number} ${number === 1 ? "reaction" : "reactions"}`);
      }
      status.textContent = reaction
        ? `${controls.get(reaction).label}: ${value.reacts[reaction]} ${value.reacts[reaction] === 1 ? "reaction" : "reactions"}.`
        : views.textContent;
    }

    async function send(event, reaction = null) {
      const payload = reaction ? {event, reaction} : {event};
      const response = await fetch(endpoint, {
        method: "POST",
        mode: "same-origin",
        credentials: "same-origin",
        cache: "no-store",
        headers: {"Content-Type": "application/json", "Accept": "application/json"},
        body: JSON.stringify(payload),
      });
      if (!response.ok) throw new Error("Feedback unavailable");
      displayCounts(await response.json(), reaction);
    }

    // A mutation may have arrived even when its response is lost. Never retry it.
    let pending = send("view").catch(() => {
      views.textContent = "Views unavailable";
      status.textContent = "Feedback is unavailable right now. Your reading is unaffected.";
    }).finally(() => {
      for (const {button} of controls.values()) button.disabled = false;
    });

    for (const [key, {button}] of controls) {
      button.addEventListener("click", () => {
        // Each explicit click is its own reaction, including repeated emoji clicks.
        pending = pending.then(() => send("reaction", key)).catch(() => {
          status.textContent = "That reaction could not be confirmed. You can keep reading.";
        });
      });
    }
  }
}
