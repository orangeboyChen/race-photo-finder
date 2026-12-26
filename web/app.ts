type Box = [x: number, y: number, width: number, height: number];
type Review = "confirmed" | "rejected";
type Phase =
  | "setup" | "inventory" | "bib" | "choose" | "inspect" | "pick"
  | "faces" | "review" | "clear" | "reconfigure" | "paused";

interface Photo {
  id: number;
  name: string;
  bib: {text: string; confidence: number; exact: boolean; box: Box} | null;
  face: Box | null;
  score: number | null;
  reference: boolean;
  review: Review | null;
}

interface ScanState {
  phase: Phase;
  root: string;
  default_root: string;
  bib: string;
  notice: string;
  counts: {
    total: number;
    bib_done: number;
    face_done: number;
    bib_failed: number;
    face_failed: number;
    no_face: number;
  };
  options: Box[];
  results: Photo[];
  total_candidates: number;
  errors: {name: string; bib_error: string | null; face_error: string | null}[];
}

interface Actions {
  start: {root: string; bib: string};
  draft: {root: string; bib: string};
  choose: {id: number};
  face: {index: number};
  review: {id: number; review: Review | null};
  folder: undefined;
  refresh: undefined;
  clear: undefined;
  back: undefined;
}

type ButtonAction = (button: HTMLButtonElement) => void | Promise<void>;

function el(id: string): HTMLElement;
function el<T extends HTMLElement>(id: string, type: {new(): T}): T;
function el(id: string, type = HTMLElement): HTMLElement {
  const element = document.getElementById(id);
  if (!(element instanceof type)) throw new Error("Missing or invalid page element: " + id);
  return element;
}

const rootInput = el("root", HTMLInputElement);
const bibInput = el("bib", HTMLInputElement);
const includeLow = el("low", HTMLInputElement);
const reviewFilter = el("review-filter", HTMLSelectElement);
const clearButton = el("clear", HTMLButtonElement);
const clearDialog = el("confirm-clear", HTMLDialogElement);
const working = new Set<Phase>(["inventory", "bib", "inspect", "faces", "clear", "reconfigure"]);

let state: ScanState | undefined;
let limit = 48;
let poll: number | undefined;
let stamp: string | null = null;
let drafts: Promise<unknown> = Promise.resolve();
let draftTimer: number | undefined;

async function post<K extends keyof Actions>(
  action: K, data: Actions[K],
): Promise<K extends "folder" ? {folder: string | null} : {ok: true}> {
  const response = await fetch("/api/" + action, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Race-Photo-Finder": "1"},
    body: JSON.stringify(data ?? {}),
  });
  if (!response.ok) {
    const result: unknown = await response.json().catch(() => null);
    const message = result && typeof result === "object" && "error" in result
      && typeof result.error === "string" ? result.error : "The action failed.";
    throw new Error(message);
  }
  return response.json();
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "The action failed.";
}

function problem(message: string) {
  el("connection").textContent = message;
  el("connection").hidden = !message;
}

async function reload() {
  clearTimeout(poll);
  const url = new URL("/api/state", location.origin);
  url.searchParams.set("limit", String(limit));
  if (includeLow.checked) url.searchParams.set("low", "1");
  url.searchParams.set("review", reviewFilter.value);
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error();
    const updated: ScanState = await response.json();
    const phaseChanged = state?.phase !== updated.phase;
    state = updated;
    if (phaseChanged && state.phase === "setup") {
      rootInput.value = state.root;
      bibInput.value = state.bib;
      includeLow.checked = false;
      reviewFilter.value = "all";
      limit = 48;
    }
    render(updated);
    if (working.has(state.phase)) poll = setTimeout(reload, 650);
  } catch {
    problem("Connection lost. Trying again. Saved work will resume when the service restarts.");
    poll = setTimeout(async () => {
      problem("");
      await reload();
    }, 1500);
  }
}

async function action<K extends Exclude<keyof Actions, "folder">>(
  name: K, body: Actions[K], button: HTMLButtonElement,
) {
  button.disabled = true;
  problem("");
  try {
    await post(name, body);
    if (name === "refresh") stamp = null;
    if (name === "clear") state = undefined;
    await reload();
  } catch (error) {
    problem(errorMessage(error));
  } finally {
    button.disabled = false;
  }
}

function draft() {
  clearTimeout(draftTimer);
  updateClear();
  const current = {root: rootInput.value, bib: bibInput.value};
  drafts = drafts.then(() => post("draft", current)).catch((error) => problem(errorMessage(error)));
}

function node<K extends keyof HTMLElementTagNameMap>(tag: K, text = "", className = "") {
  const result = document.createElement(tag);
  if (text) result.textContent = text;
  if (className) result.className = className;
  return result;
}

function control(text: string, callback: ButtonAction, className = "secondary") {
  const button = node("button", text, className);
  button.type = "button";
  button.addEventListener("click", () => callback(button));
  return button;
}

function mark(bounds: Box, kind: "bib" | "face", title: string, choose?: ButtonAction) {
  const box = choose ? control("", choose, "box " + kind) : node("span", "", "box " + kind);
  const [x, y, width, height] = bounds;
  Object.assign(box.style, {
    left: `${x * 100}%`, top: `${y * 100}%`, width: `${width * 100}%`, height: `${height * 100}%`,
  });
  if (y < 0.09) box.classList.add("on-top");
  box.append(node("span", title));
  if (choose) box.setAttribute("aria-label", "Choose " + title.toLowerCase());
  return box;
}

function article(photo: Photo, {phase, options}: ScanState) {
  const card = node("article");
  const url = "/photo/" + photo.id;
  const frame = node(phase === "pick" ? "div" : "a", "", "frame");
  if (frame instanceof HTMLAnchorElement) {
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

  if (phase === "pick") {
    options.forEach((box, index) => {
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

  if (phase === "choose") {
    info.append(control("Use this bib photo", (button) => action("choose", {id: photo.id}, button), ""));
  }
  if (phase === "review") {
    const review = node("div", "", "actions");
    const decide = (value: Review | null): ButtonAction => (button) => action("review", {id: photo.id, review: value}, button);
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

const titles: Record<Exclude<Phase, "setup">, [string, string]> = {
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
  clearButton.hidden = ["clear", "reconfigure"].includes(state.phase) ||
    (state.phase === "setup" && !bibInput.value && rootInput.value === state.default_root);
}

function render(snapshot: ScanState) {
  const {phase, bib, root, notice, counts, errors, results, options, total_candidates: total} = snapshot;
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
    const progress = el("progress", HTMLProgressElement);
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
    el("results").replaceChildren(...results.map((photo) => article(photo, snapshot)));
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
  await action("start", {root: rootInput.value, bib: bibInput.value}, el("scan", HTMLButtonElement));
});
el("browse").addEventListener("click", async () => {
  const button = el("browse", HTMLButtonElement);
  button.disabled = true;
  problem("");
  try {
    const {folder} = await post("folder", undefined);
    if (folder) {
      rootInput.value = folder;
      draft();
    }
  } catch (error) {
    problem(errorMessage(error));
  } finally {
    button.disabled = false;
  }
});
for (const input of [rootInput, bibInput]) {
  input.addEventListener("input", () => {
    updateClear();
    clearTimeout(draftTimer);
    draftTimer = setTimeout(draft, 120);
  });
  input.addEventListener("change", draft);
}
const refresh = el("refresh", HTMLButtonElement);
refresh.addEventListener("click", () => action("refresh", undefined, refresh));
const back = el("back", HTMLButtonElement);
back.addEventListener("click", () => action("back", undefined, back));
clearButton.addEventListener("click", () => {
  clearDialog.returnValue = "";
  clearDialog.showModal();
});
clearDialog.addEventListener("close", async () => {
  if (clearDialog.returnValue !== "clear") return;
  clearTimeout(draftTimer);
  await drafts;
  await action("clear", undefined, clearButton);
});
el("more").addEventListener("click", () => {
  limit += 48;
  void reload();
});
for (const input of [reviewFilter, includeLow]) input.addEventListener("change", () => {
  limit = 48;
  void reload();
});
void reload();
