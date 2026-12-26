"use strict";

const el = (id) => document.getElementById(id);
const working = new Set(["inventory", "bib", "inspect", "faces", "clear", "reconfigure"]);
let state;
let limit = 48;
let poll;
let stamp;
let drafts = Promise.resolve();
let draftTimer;

async function post(action, data = {}) {
  const response = await fetch("/api/" + action, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Race-Photo-Finder": "1"},
    body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "The action failed.");
  return result;
}

function problem(message) {
  el("connection").textContent = message;
  el("connection").hidden = !message;
}

async function reload() {
  clearTimeout(poll);
  const url = new URL("/api/state", location.origin);
  url.searchParams.set("limit", limit);
  if (el("low").checked) url.searchParams.set("low", "1");
  url.searchParams.set("review", el("review-filter").value);
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error();
    const updated = await response.json();
    const phaseChanged = state?.phase !== updated.phase;
    state = updated;
    if (phaseChanged && state.phase === "setup") {
      el("root").value = state.root;
      el("bib").value = state.bib;
      el("low").checked = false;
      el("review-filter").value = "all";
      limit = 48;
    }
    render();
    if (working.has(state.phase)) poll = setTimeout(reload, 650);
  } catch {
    problem("Connection lost. Trying again. Saved work will resume when the service restarts.");
    poll = setTimeout(async () => {
      problem("");
      await reload();
    }, 1500);
  }
}

async function action(name, body, button) {
  if (button) button.disabled = true;
  problem("");
  try {
    await post(name, body);
    if (name === "refresh") stamp = null;
    if (name === "clear") state = undefined;
    await reload();
  } catch (error) {
    problem(error.message);
  } finally {
    if (button) button.disabled = false;
  }
}

function draft() {
  clearTimeout(draftTimer);
  updateClear();
  const current = {root: el("root").value, bib: el("bib").value};
  drafts = drafts.then(() => post("draft", current)).catch((error) => problem(error.message));
}

function node(tag, text, className) {
  const result = document.createElement(tag);
  if (text) result.textContent = text;
  if (className) result.className = className;
  return result;
}

function control(text, callback, className = "secondary") {
  const button = node("button", text, className);
  button.type = "button";
  button.addEventListener("click", () => callback(button));
  return button;
}

function mark(bounds, kind, title, choose) {
  const box = choose ? control("", choose, "box " + kind) : node("span", "", "box " + kind);
  const [x, y, width, height] = bounds.map((value) => value * 100);
  Object.assign(box.style, {left: x + "%", top: y + "%", width: width + "%", height: height + "%"});
  if (y < 9) box.classList.add("on-top");
  box.append(node("span", title));
  if (choose) box.setAttribute("aria-label", "Choose " + title.toLowerCase());
  return box;
}

function article(photo) {
  const card = node("article");
  const url = "/photo/" + photo.id;
  const frame = node(state.phase === "pick" ? "div" : "a", "", "frame");
  if (frame.tagName === "A") {
    frame.href = url + "/original";
    frame.target = "_blank";
    frame.rel = "noopener";
    frame.setAttribute("aria-label", "Open original " + photo.name);
  }
  const image = node("img");
  image.alt = photo.name;
  image.loading = "lazy";
  image.src = url + "/preview";
  image.addEventListener("error", () => {
    frame.replaceChildren(node("span", "Preview unavailable. Refresh to recheck the original.", "frame-missing"));
  });
  frame.append(image);
  if (photo.bib) frame.append(mark(photo.bib.box, "bib", "Bib " + photo.bib.text));
  if (photo.face) frame.append(mark(photo.face, "face", photo.reference ? "Reference" : "Face"));
  const info = node("div", "", "info");
  info.append(node("strong", photo.name));
  const tags = node("div", "", "tags");
  if (photo.bib) {
    const confidence = (photo.bib.confidence * 100).toFixed(0) + "%";
    const reading = photo.bib.exact ? "OCR " : "Check OCR ";
    tags.append(node("span", reading + confidence, "tag bib"));
  }
  if (photo.reference) tags.append(node("span", "Reference photo", "tag face"));
  if (photo.score !== null) {
    tags.append(node("span", "Face similarity " + photo.score.toFixed(3), "tag face"));
  }
  if (photo.review) tags.append(node("span", photo.review === "confirmed" ? "Confirmed" : "Rejected", "tag"));
  if (tags.children.length) info.append(tags);

  if (state.phase === "pick") {
    state.options.forEach((box, index) => {
      frame.append(mark(box, "face", "Face " + (index + 1), (button) => action("face", {index}, button)));
    });
  }

  const links = node("div", "", "actions");
  const original = node("a", "Open original", "button secondary");
  original.href = url + "/original";
  original.target = "_blank";
  original.rel = "noopener";
  const download = node("a", "Download");
  download.className = "button secondary";
  download.href = url + "/download";
  download.download = "";
  links.append(original, download);
  info.append(links);

  if (state.phase === "choose") {
    info.append(control("Use this bib photo", (button) => action("choose", {id: photo.id}, button), ""));
  }
  if (state.phase === "review") {
    const review = node("div", "", "actions");
    const decide = (value) => (button) => action("review", {id: photo.id, review: value}, button);
    if (photo.review) {
      review.append(control("Undo review", decide(null)));
    } else {
      review.append(control("Confirm", decide("confirmed"), ""), control("Reject", decide("rejected")));
    }
    info.append(review);
  }
  card.append(frame, info);
  return card;
}

const titles = {
  inventory: ["Finding photos", "Checking the selected folder for originals."],
  bib: ["Scanning bib numbers", "Yellow boxes show where Vision read the bib number."],
  choose: ["Choose a bib photo", "Check the yellow box and choose a photo that shows the runner’s face."],
  inspect: ["Checking the bib photo", "Looking for faces in the selected photo."],
  pick: ["Choose the runner’s face", "Select one of the blue boxes to use that face as your reference."],
  faces: ["Ranking face candidates", "Blue boxes show faces ranked against your selected reference."],
  review: ["Review photo candidates", "Open the originals and confirm or reject each candidate. Face similarity is a ranking score."],
  clear: ["Clearing the search", "Removing saved progress and previews."],
  reconfigure: ["Updating analysis", "Preparing to rebuild detections."],
  paused: ["Scan paused", "Check the message below, then retry or clear the search."],
};

function updateClear() {
  if (!state) return;
  el("clear").hidden = ["clear", "reconfigure"].includes(state.phase) ||
    (state.phase === "setup" && !el("bib").value && el("root").value === state.default_root);
}

function render() {
  const {phase, bib, root, notice, counts, errors, results, options, total_candidates: total} = state;
  el("setup").hidden = phase !== "setup";
  el("workflow").hidden = phase === "setup";
  updateClear();
  el("back").hidden = phase !== "pick" && phase !== "review";
  el("refresh").hidden = phase === "setup" || working.has(phase);
  el("filters").hidden = phase !== "review";
  if (phase !== "setup") {
    el("context").textContent = "Bib " + bib + " · " + root.split("/").filter(Boolean).at(-1);
    const [title, hint] = titles[phase];
    el("step").textContent = title;
    el("guidance").textContent = hint;
  }
  el("notice").hidden = !notice;
  el("notice").textContent = notice;
  el("scan-progress").hidden = !["inventory", "bib", "faces"].includes(phase);
  if (!el("scan-progress").hidden) {
    const progress = el("progress");
    if (phase === "inventory") {
      progress.removeAttribute("value");
      el("progress-label").textContent = "";
    } else {
      const done = counts[phase === "faces" ? "face_done" : "bib_done"];
      progress.max = Math.max(1, counts.total);
      progress.value = done;
      el("progress-label").textContent = done + " of " + counts.total + " photos scanned";
    }
  }
  el("failures").hidden = !errors.length;
  if (errors.length) {
    el("failure-summary").textContent = counts.bib_failed + " bib scan errors · " +
      counts.face_failed + " face scan errors";
    el("failure-list").replaceChildren(...errors.map((error) => node("li",
      error.name + " · " + [...new Set([error.bib_error, error.face_error].filter(Boolean))].join(" "))));
  }
  const signature = JSON.stringify([phase, results, options]);
  if (signature !== stamp) {
    el("results").classList.toggle("picking", phase === "pick");
    el("results").replaceChildren(...results.map(article));
    stamp = signature;
  }
  el("empty").hidden = !["choose", "review"].includes(phase) || !!total;
  if (phase === "choose") {
    el("empty").textContent = counts.total
      ? "No bib candidates. Check the bib number or refresh after adding photos."
      : "No supported photos found. Add JPEG, PNG or WebP files and refresh the folder.";
  } else if (phase === "review") {
    el("empty").textContent = "No candidates in this view.";
    el("guidance").textContent += " " + counts.no_face + " photos had no detected face.";
  }
  el("more").hidden = results.length >= total || limit >= 20000;
}

el("setup").addEventListener("submit", async (event) => {
  event.preventDefault();
  clearTimeout(draftTimer);
  await drafts;
  await action("start", {root: el("root").value, bib: el("bib").value}, el("scan"));
});
el("browse").addEventListener("click", async () => {
  const button = el("browse");
  button.disabled = true;
  problem("");
  try {
    const {folder} = await post("folder");
    if (folder) {
      el("root").value = folder;
      draft();
    }
  } catch (error) {
    problem(error.message);
  } finally {
    button.disabled = false;
  }
});
for (const input of [el("root"), el("bib")]) {
  input.addEventListener("input", () => {
    updateClear();
    clearTimeout(draftTimer);
    draftTimer = setTimeout(draft, 120);
  });
  input.addEventListener("change", draft);
}
el("refresh").addEventListener("click", () => action("refresh", {}, el("refresh")));
el("back").addEventListener("click", () => action("back", {}, el("back")));
el("clear").addEventListener("click", () => {
  el("confirm-clear").returnValue = "";
  el("confirm-clear").showModal();
});
el("confirm-clear").addEventListener("close", async (event) => {
  if (event.target.returnValue !== "clear") return;
  clearTimeout(draftTimer);
  await drafts;
  await action("clear", {}, el("clear"));
});
el("more").addEventListener("click", () => {
  limit += 48;
  void reload();
});
for (const input of [el("review-filter"), el("low")]) input.addEventListener("change", () => {
  limit = 48;
  void reload();
});
void reload();
