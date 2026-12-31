import { $, api, clock, errorText, h, KIND } from "./common.js";

const me = await api("GET", "/api/me");
const isAdmin = me.role === "admin";
for (const el of document.querySelectorAll('[data-role="admin"]')) el.hidden = !isAdmin;

let cfg = await api("GET", "/api/settings");
let tracks = [];
let live = null;
let wishes = [];

// --- Kleine Helfer ---------------------------------------------------------------------------

let toastTimer;
function toast(text, bad = false) {
  const el = $("#toast");
  el.textContent = text;
  el.className = `toast show${bad ? " bad" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), bad ? 7000 : 3000);
}

/** Führt eine Aktion aus und zeigt Erfolg oder Fehler an. */
async function run(action, done) {
  try {
    const result = await action();
    if (done) toast(done);
    return result;
  } catch (error) {
    toast(error.message, true);
    return undefined;
  }
}

/** Löschen braucht einen zweiten Klick auf denselben Knopf. */
function dangerButton(label, confirmLabel, action) {
  let timer;
  const button = h("button", { type: "button", className: "danger" }, label);
  button.addEventListener("click", () => {
    if (button.classList.contains("armed")) return action();
    button.classList.add("armed");
    button.textContent = confirmLabel;
    clearTimeout(timer);
    timer = setTimeout(() => {
      button.classList.remove("armed");
      button.textContent = label;
    }, 4000);
  });
  return button;
}

const ago = (time) => {
  const minutes = Math.round((Date.now() / 1000 - time) / 60);
  if (minutes < 60) return `vor ${Math.max(1, minutes)} Min.`;
  if (minutes < 48 * 60) return `vor ${Math.round(minutes / 60)} Std.`;
  return `vor ${Math.round(minutes / 1440)} Tagen`;
};

const fullTitle = (t) => (t.artist ? `${t.artist} – ${t.title}` : t.title);
const length = (seconds) => (seconds >= 3600 ? `${clock(seconds)} Std.` : `${clock(seconds)} Min.`);

function dialog(id, values = {}) {
  const box = $(id);
  const form = box.querySelector("form");
  form.reset();
  for (const [name, value] of Object.entries(values)) form.elements[name].value = value;
  box.returnValue = "cancel";
  box.showModal();
  return new Promise((resolve) => {
    box.addEventListener(
      "close",
      () => resolve(box.returnValue === "ok" ? Object.fromEntries(new FormData(form)) : null),
      { once: true },
    );
  });
}

function ask(title, label, ok, attributes = {}) {
  $("#ask-title").textContent = title;
  $("#ask-label").textContent = label;
  $("#ask-ok").textContent = ok;
  const input = $("#ask input");
  input.removeAttribute("minlength");
  input.removeAttribute("maxlength");
  for (const [k, v] of Object.entries(attributes)) input.setAttribute(k, v);
  return dialog("#ask").then((values) => values?.value);
}

// --- Reiter ----------------------------------------------------------------------------------

function showTab() {
  const links = [...document.querySelectorAll('#tabs a[href^="#"]:not([hidden])')];
  const active = links.find((a) => a.hash === location.hash) ?? links[0];
  for (const a of links) {
    if (a === active) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
    $(`#${a.hash.slice(2)}`).hidden = a !== active;
  }
  showTitle();
  if (active.hash === "#/zugaenge") loadUsers();
}

/** Offene Wünsche stehen auch im Titel, damit man sie bei anderen Browser-Tabs im Vordergrund sieht. */
function showTitle() {
  const waiting = wishes.filter((w) => w.state === "open").length;
  const tab = $("#tabs a[aria-current]").firstChild.textContent;
  document.title = `${waiting ? `(${waiting}) ` : ""}${tab} – ${live?.name ?? "Radio"}`;
}
addEventListener("hashchange", () => {
  showTab();
  scrollTo(0, 0);
});

// --- Sendung ---------------------------------------------------------------------------------

async function refreshLive() {
  const state = await api("GET", "/api/live").catch(() => null);
  $("#lamp").classList.toggle("on", Boolean(state?.track));
  if (!state) {
    $("#live-meta").textContent = "Keine Verbindung zum Server";
    return;
  }
  live = { ...state, at: Date.now() };
  $("#live-title").textContent = state.track ? fullTitle(state.track) : "Sendepause";
  $("#skip").disabled = !state.track;
  $("#listeners").textContent = state.listener_names.length
    ? `Gerade dabei: ${state.listener_names.join(", ")}`
    : "";
  tick();
  renderQueue();
  markCarts();
}

function tick() {
  if (!live) return;
  const people = `${live.listeners} Hörer`;
  if (!live.track) {
    $("#live-meta").textContent = `Keine Musik in der Rotation, ${people}`;
    return;
  }
  const left = live.track.length - live.position - (Date.now() - live.at) / 1000;
  const over = live.overlay ? `, darüber: ${live.overlay.title}` : "";
  $("#live-meta").textContent = `${KIND[live.track.kind]}, noch ${clock(left)}${over}, ${people}`;
}

let queueShown = "";
function renderQueue() {
  const key = JSON.stringify(live.queue);
  if (key === queueShown) return;
  queueShown = key;
  const rows = live.queue.map((q) =>
    h("li", {},
      h("div", { className: "what" },
        h("p", {}, fullTitle(q)),
        h("p", {}, [KIND[q.kind], clock(q.length), q.planned ? "nach Plan" : q.added_by_name && `von ${q.added_by_name}`].filter(Boolean).join(", "))),
      (isAdmin || q.added_by === me.id) &&
        h("button", {
          onclick: () => run(() => api("DELETE", `/api/queue/${q.id}`)).then(refreshLive),
        }, "Entfernen")));
  $("#queue").replaceChildren(
    ...(rows.length ? rows : [h("li", { className: "dim" }, "Leer. Titel kommen unter „Musik“ über „Einreihen“ hierher.")]),
  );
}

// --- Liedwünsche -----------------------------------------------------------------------------

const videoUrl = (id) => `https://www.youtube.com/watch?v=${id}`;
const watch = (id, text) => h("a", { href: videoUrl(id), target: "_blank", rel: "noopener noreferrer" }, text);

let wishesShown = "";
async function refreshWishes() {
  wishes = (await api("GET", "/api/wishes").catch(() => null)) ?? wishes;
  const key = JSON.stringify(wishes);
  if (key === wishesShown) return;
  wishesShown = key;
  const waiting = wishes.filter((w) => w.state === "open").length;
  $("#wish-count").textContent = waiting;
  $("#wish-count").hidden = !waiting;
  $("#wishes").replaceChildren(
    ...(wishes.length ? wishes.map(wishRow) : [h("li", { className: "dim" }, "Zurzeit keine.")]),
  );
  showTitle();
}

function wishRow(w) {
  const from = w.track
    ? [`, im Pool${fullTitle(w.track) === fullTitle(w) ? "" : ` als „${fullTitle(w.track)}“`}`]
    : w.video ? [", ", watch(w.video, "YouTube-Link")] : [];
  // Ohne Pool-Treffer und Link, oder wenn der Link nicht ging, muss man das Video erst aussuchen.
  const search = !w.track && (!w.video || w.error);
  const settle = (action, done) => run(action, done).then(() => Promise.all([refreshWishes(), refreshLive(), refreshJobs()]));
  return h("li", {},
    h("div", { className: "what" }, h("p", {}, fullTitle(w)), h("p", {}, `von ${w.user_name}`, from),
      w.error && h("p", { className: "error" }, w.error)),
    w.state === "loading"
      ? h("p", { className: "dim" }, "Wird von YouTube geladen, läuft danach.")
      : h("div", { className: "actions" },
          h("button", {
            onclick: search ? () => findSong(w) : () => settle(() => api("POST", `/api/wishes/${w.id}/accept`),
              w.track ? `„${w.title}“ eingereiht` : `„${w.title}“ wird geladen und dann gespielt`),
          }, search ? "Annehmen …" : "Annehmen"),
          h("button", { onclick: () => settle(() => api("POST", `/api/wishes/${w.id}/decline`), "Abgelehnt") }, "Ablehnen")));
}

const findBox = $("#find-song");
let finding = null;

async function findSong(w) {
  finding = w;
  $("#find-title").textContent = fullTitle(w);
  $("#find-problem").textContent = w.error;
  $("#find-hint").textContent = "YouTube wird durchsucht …";
  $("#find-error").textContent = "";
  $("#find-url").value = "";
  $("#find-results").replaceChildren();
  findBox.showModal();
  let hits;
  try {
    hits = await api("GET", `/api/wishes/${w.id}/search`);
  } catch (error) {
    if (finding !== w) return;
    const query = encodeURIComponent(`${w.artist} ${w.title}`);
    $("#find-hint").replaceChildren(`${error.message} `,
      h("a", { href: `https://www.youtube.com/results?search_query=${query}`, target: "_blank", rel: "noopener noreferrer" }, "Selbst auf YouTube suchen"));
    return;
  }
  if (finding !== w) return;
  $("#find-hint").textContent = hits.length ? "Welche Aufnahme soll es sein?" : "Nichts gefunden.";
  $("#find-results").replaceChildren(...hits.map((x) =>
    h("li", {},
      h("div", { className: "what" }, h("p", {}, watch(x.video, x.title)),
        h("p", {}, [x.channel, x.length && clock(x.length), x.too_long && "zu lang"].filter(Boolean).join(", "))),
      h("button", { type: "button", disabled: x.too_long, onclick: () => takeSong(videoUrl(x.video)) }, "Nehmen"))));
}

async function takeSong(url) {
  $("#find-error").textContent = "";
  try {
    await api("POST", `/api/wishes/${finding.id}/accept`, { url });
  } catch (error) {
    $("#find-error").textContent = error.message;
    return;
  }
  toast(`„${finding.title}“ angenommen`);
  findBox.close();
  refreshWishes();
  refreshLive();
  refreshJobs();
}
$("#find-paste").addEventListener("click", () => takeSong($("#find-url").value));
$("#find-url").addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault(); // sonst schließt die Eingabetaste das Fenster
  takeSong(event.target.value);
});
findBox.addEventListener("close", () => (finding = null));

// --- Spots abspielen -------------------------------------------------------------------------

const MODES = {
  over: "Die Musik wird leiser und läuft unter dem Spot weiter.",
  now: "Der laufende Titel wird ausgeblendet, danach geht es mit dem nächsten weiter.",
  next: "Der Spot läuft, sobald der aktuelle Titel zu Ende ist.",
};
const savedMode = localStorage.getItem("fire-mode");
let mode = savedMode in MODES ? savedMode : "over";
for (const input of document.querySelectorAll("#fire-mode input")) {
  input.checked = input.value === mode;
  input.addEventListener("change", () => {
    mode = input.value;
    localStorage.setItem("fire-mode", mode);
    $("#mode-hint").textContent = MODES[mode];
  });
}
$("#mode-hint").textContent = MODES[mode];

function fire(track) {
  const path = mode === "next" ? `/api/queue/${track.id}` : `/api/live/${mode}/${track.id}`;
  const message = mode === "next" ? "läuft nach dem aktuellen Titel" : "geht auf Sendung";
  return run(() => api("POST", path), `„${track.title}“ ${message}`).then(() => setTimeout(refreshLive, 1300));
}

function renderCarts() {
  const group = (kind, heading) => {
    const items = tracks.filter((t) => t.kind === kind).sort((a, b) => a.title.localeCompare(b.title, "de"));
    return items.length
      ? [h("h2", {}, heading), h("div", { className: "cart-grid" }, items.map((t) =>
          h("button", { className: "cart", "data-track": t.id, onclick: () => fire(t) },
            h("strong", {}, t.title), h("span", {}, clock(t.length)))))]
      : [];
  };
  const groups = [...group("jingle", "Ansagen"), ...group("ad", "Werbung")];
  $("#carts").replaceChildren(...(groups.length ? groups : [
    h("p", {}, "Noch keine Spots vorhanden. ", h("a", { href: "#/spots" }, "Ansagen und Werbung hochladen")),
  ]));
  markCarts();
}

function markCarts() {
  const playing = live && [live.track?.id, live.overlay?.id].map(String);
  for (const cart of document.querySelectorAll(".cart")) {
    cart.classList.toggle("playing", Boolean(playing?.includes(cart.dataset.track)));
  }
}

$("#skip").addEventListener("click", () =>
  run(() => api("POST", "/api/live/skip")).then(() => setTimeout(refreshLive, 1400)));

// --- Pool ------------------------------------------------------------------------------------

const PAGE = 200;
let visible = PAGE;

async function loadTracks() {
  tracks = (await run(() => api("GET", "/api/tracks"))) ?? tracks;
  renderTracks();
  if (isAdmin) {
    loadPlans();
    renderCarts();
    for (const kind of ["jingle", "ad"]) {
      const items = tracks.filter((t) => t.kind === kind);
      $(`#${kind}-list`).replaceChildren(
        ...(items.length ? items.map(trackRow) : [h("li", { className: "dim" }, "Noch nichts vorhanden.")]),
      );
    }
  }
}

function renderTracks() {
  const words = $("#search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const music = tracks.filter((t) => t.kind === "music");
  const found = music.filter((t) => words.every((w) => fullTitle(t).toLowerCase().includes(w)));
  const total = music.filter((t) => t.enabled).reduce((sum, t) => sum + t.length, 0);
  $("#pool-size").textContent = `${music.length} Titel, ${length(total)} in Rotation`;
  const empty = words.length ? "Kein Treffer." : "Noch keine Musik. Lade oben die ersten Titel hoch, dann geht der Sender los.";
  $("#tracks").replaceChildren(
    ...(found.length ? found.slice(0, visible).map(trackRow) : [h("li", { className: "dim" }, empty)]),
  );
  $("#more").hidden = found.length <= visible;
}
$("#search").addEventListener("input", () => {
  visible = PAGE;
  renderTracks();
});
$("#more").addEventListener("click", () => {
  visible += PAGE;
  renderTracks();
});

function trackRow(t) {
  const mine = isAdmin || (t.kind === "music" && t.added_by === me.id);
  const patch = (changes, done) => run(() => api("PATCH", `/api/tracks/${t.id}`, changes), done).then(loadTracks);
  return h("li", {},
    h("div", { className: t.enabled ? "what" : "what off" },
      h("p", {}, fullTitle(t)),
      h("p", {}, [t.last_played ? `lief ${ago(t.last_played)}` : "noch nie gelaufen", t.kind !== "music" && t.play_count > 0 && `insgesamt ${t.play_count}-mal`, t.added_by_name && `von ${t.added_by_name}`].filter(Boolean).join(", "))),
    h("span", { className: "time" }, clock(t.length)),
    mine && h("label", { className: "rotation" },
      h("input", { type: "checkbox", checked: Boolean(t.enabled), onchange: (e) => patch({ enabled: e.target.checked }) }),
      "in Rotation"),
    h("div", { className: "actions" },
      h("button", { onclick: (e) => togglePreview(t, e.currentTarget), "data-preview": t.id }, "Vorhören"),
      h("button", { onclick: () => run(() => api("POST", `/api/queue/${t.id}`), `„${t.title}“ eingereiht`).then(refreshLive) }, "Einreihen"),
      t.kind !== "music" && h("button", { onclick: () => editPlan({ track_id: t.id }) }, "Planen"),
      mine && h("button", {
        onclick: async () => {
          const values = await dialog("#edit-track", { title: t.title, artist: t.artist });
          if (values) patch(values, "Gespeichert");
        },
      }, "Bearbeiten"),
      mine && dangerButton("Löschen", "Wirklich löschen?", () =>
        run(() => api("DELETE", `/api/tracks/${t.id}`), `„${t.title}“ gelöscht`).then(loadTracks))));
}

// --- Sendeplan -------------------------------------------------------------------------------

const DAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
const PLAN_MODES = { over: "über die Musik", now: "sofort", next: "nach dem laufenden Titel" };
const PLAN_HINTS = {
  over: MODES.over,
  now: MODES.now,
  next: "Je nach Länge des laufenden Titels kommt der Spot ein paar Minuten später.",
};
const planBox = $("#edit-plan");
const planForm = planBox.querySelector("form");
let planEntry = {};

planForm.querySelector(".days").append(...DAYS.map((day, i) =>
  h("label", {}, h("input", { type: "checkbox", name: "days", value: i }), h("span", {}, day))));

function dayNames(days) {
  const key = days.join("");
  if (key === "0123456") return "Täglich";
  if (key === "01234") return "Mo bis Fr";
  return days.map((d) => DAYS[d]).join(", ");
}

/** Die Zeiten kommen in der Uhr des Servers und werden so angezeigt, wie sie sind. */
const day = (iso) => new Date(`${iso.slice(0, 10)}T12:00`).toLocaleDateString("de", { weekday: "short", day: "numeric", month: "long", year: "numeric" });

async function loadPlans() {
  const plan = await api("GET", "/api/schedules").catch(() => null);
  if (!plan) return;
  const drift = Math.abs(new Date(plan.server_time) - Date.now()) / 60000;
  $("#plan-clock").textContent = drift > 3
    ? `Die Uhr des Servers zeigt ${plan.server_time.slice(11)} Uhr. Nach ihr richtet sich der Plan. Die Zeitzone steht in der Datei .env unter TZ.`
    : "";
  const rows = plan.entries.map((p) => {
    const before = p.rule === "before";
    const what = before
      ? `Immer vor „${fullTitle({ title: p.before_title, artist: p.before_artist })}“`
      : `${p.date ? day(p.date) : dayNames(p.days)} um ${p.time} Uhr, ${PLAN_MODES[p.mode]}`;
    const next = before ? "" : !p.next_run ? ", vorbei" : p.date ? "" : `, nächstes Mal ${day(p.next_run)}`;
    return h("li", {},
      h("div", { className: before || p.next_run ? "what" : "what off" }, h("p", {}, p.title), h("p", {}, what + next)),
      h("div", { className: "actions" },
        h("button", { onclick: () => editPlan(p) }, "Bearbeiten"),
        dangerButton("Löschen", "Wirklich löschen?", () =>
          run(() => api("DELETE", `/api/schedules/${p.id}`), "Termin gelöscht").then(loadPlans))));
  });
  $("#plan-list").replaceChildren(...(rows.length ? rows : [h("li", { className: "dim" }, "Noch nichts geplant.")]));
}

function showPlanFields() {
  const { when, mode: how, time, date } = planForm.elements;
  for (const el of planForm.querySelectorAll("[data-when]")) el.hidden = !el.dataset.when.split(" ").includes(when.value);
  time.required = when.value !== "before";
  date.required = when.value === "date";
  $("#plan-mode-hint").textContent = PLAN_HINTS[how.value];
}
planForm.addEventListener("change", showPlanFields);

function listPlanSongs() {
  const words = $("#plan-search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const select = planForm.elements.before_id;
  const chosen = select.value || String(planEntry.before_id ?? "");
  const found = tracks
    .filter((t) => t.kind === "music" && words.every((w) => fullTitle(t).toLowerCase().includes(w)))
    .sort((a, b) => fullTitle(a).localeCompare(fullTitle(b), "de"));
  select.replaceChildren(...found.map((t) => h("option", { value: t.id }, fullTitle(t))));
  select.value = chosen;
  if (found.length === 1) select.value = found[0].id;
}
$("#plan-search").addEventListener("input", listPlanSongs);

function editPlan(entry) {
  const spots = (kind) => tracks.filter((t) => t.kind === kind).sort((a, b) => a.title.localeCompare(b.title, "de"));
  const groups = [["Ansagen", spots("jingle")], ["Werbung", spots("ad")]].filter(([, items]) => items.length);
  if (!groups.length) {
    toast("Lade zuerst eine Ansage oder Werbung hoch.", true);
    return;
  }
  planEntry = entry;
  planForm.reset();
  planForm.querySelector(".error").textContent = "";
  $("#plan-title").textContent = entry.id ? "Termin bearbeiten" : "Termin anlegen";
  const { track_id, when, days, date, time, mode: how, before_id } = planForm.elements;
  track_id.replaceChildren(...groups.map(([label, items]) =>
    h("optgroup", { label }, items.map((t) => h("option", { value: t.id }, t.title)))));
  if (entry.track_id) track_id.value = entry.track_id;
  when.value = entry.rule === "before" ? "before" : entry.date ? "date" : "days";
  for (const box of days) box.checked = !entry.days?.length || entry.days.includes(Number(box.value));
  date.value = entry.date ?? "";
  time.value = entry.time ?? "";
  how.value = entry.mode ?? "over";
  before_id.replaceChildren();
  listPlanSongs();
  showPlanFields();
  planBox.showModal();
}
$("#add-plan").addEventListener("click", () => editPlan({}));
$("#plan-cancel").addEventListener("click", () => planBox.close());

planForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const { track_id, when, days, date, time, mode: how, before_id } = planForm.elements;
  const body = { track_id: Number(track_id.value), rule: when.value === "before" ? "before" : "time" };
  if (when.value === "before") body.before_id = Number(before_id.value) || null;
  else Object.assign(body, { time: time.value, mode: how.value });
  if (when.value === "days") body.days = [...days].filter((box) => box.checked).map((box) => Number(box.value));
  if (when.value === "date") body.date = date.value;
  try {
    await api(planEntry.id ? "PUT" : "POST", `/api/schedules${planEntry.id ? `/${planEntry.id}` : ""}`, body);
    planBox.close();
    toast("Termin gespeichert");
    loadPlans();
  } catch (error) {
    planForm.querySelector(".error").textContent = error.message;
  }
});

const player = $("#preview");
function togglePreview(track, button) {
  const same = player.dataset.track === String(track.id) && !player.paused;
  player.pause();
  for (const b of document.querySelectorAll("[data-preview]")) b.textContent = "Vorhören";
  if (same) return;
  player.dataset.track = track.id;
  player.src = `/api/tracks/${track.id}/audio`;
  button.textContent = "Stopp";
  player.play().catch((error) => {
    if (error.name === "AbortError") return;
    button.textContent = "Vorhören";
    toast("Dieses Format kann der Browser nicht vorspielen. Im Radio läuft es trotzdem.", true);
  });
}
player.addEventListener("ended", () => {
  for (const b of document.querySelectorAll("[data-preview]")) b.textContent = "Vorhören";
});

// --- Aufnahme --------------------------------------------------------------------------------

const uploads = []; // laufende und gescheiterte Übertragungen dieses Fensters
let jobs = [];
let uploading = false;

function send(entry) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/upload?${new URLSearchParams({ filename: entry.file.name, kind: entry.kind })}`);
    xhr.upload.addEventListener("progress", (e) => {
      entry.progress = (e.loaded / e.total) * 100;
      renderJobs();
    });
    xhr.addEventListener("loadend", () => {
      if (xhr.status === 202) uploads.splice(uploads.indexOf(entry), 1);
      else {
        entry.state = "error";
        entry.error = xhr.status ? errorText(xhr.responseText) : "Übertragung abgebrochen.";
      }
      resolve();
    });
    xhr.send(entry.file);
  });
}

async function upload(files, kind) {
  for (const file of files) {
    const tooBig = file.size > cfg.max_upload_mb * 1024 * 1024;
    uploads.push({
      file, kind, label: file.name,
      state: tooBig ? "error" : "queued",
      error: tooBig ? `Die Datei ist größer als die erlaubten ${cfg.max_upload_mb} MB.` : "",
    });
  }
  renderJobs();
  if (uploading) return;
  uploading = true;
  for (let next; (next = uploads.find((u) => u.state === "queued")); ) {
    next.state = "uploading";
    await send(next);
    await refreshJobs();
  }
  uploading = false;
}

for (const zone of document.querySelectorAll(".drop")) {
  const input = zone.querySelector("input");
  input.addEventListener("change", () => {
    upload([...input.files], zone.dataset.kind);
    input.value = "";
  });
  for (const event of ["dragenter", "dragover"]) {
    zone.addEventListener(event, (e) => {
      e.preventDefault();
      zone.classList.add("over");
    });
  }
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("over");
    upload([...e.dataTransfer.files], zone.dataset.kind);
  });
}

$(".youtube").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const error = form.querySelector(".error");
  error.textContent = "";
  try {
    await api("POST", "/api/youtube", { url: form.elements.url.value, kind: form.dataset.kind });
    form.reset();
    refreshJobs();
  } catch (e) {
    error.textContent = e.message;
  }
});

const STATE = {
  queued: "wartet", uploading: "wird übertragen", waiting: "wartet",
  downloading: "wird von YouTube geladen", analysing: "wird eingemessen", done: "im Pool",
};
const isActive = (j) => !["done", "error"].includes(j.state);

function renderJobs() {
  for (const box of document.querySelectorAll(".jobs")) {
    const here = (j) => (j.kind === "music") === Boolean(box.closest("#musik"));
    const all = [...uploads, ...jobs].filter(here);
    if (!all.length) {
      box.replaceChildren();
      continue;
    }
    box.replaceChildren(
      h("ul", { className: "list" }, all.map((j) =>
        h("li", {},
          h("div", { className: "what" }, h("p", {}, j.label), j.error && h("p", { className: "error" }, j.error)),
          isActive(j) && typeof j.progress === "number" && h("progress", { max: 100, value: j.progress }),
          j.state !== "error" && h("span", { className: j.state === "done" ? "ok" : "dim" }, STATE[j.state])))),
      all.some((j) => !isActive(j)) ? h("button", { onclick: clearJobs }, "Erledigte ausblenden") : "",
    );
  }
}

async function clearJobs() {
  for (let i = uploads.length - 1; i >= 0; i--) if (uploads[i].state === "error") uploads.splice(i, 1);
  await run(() => api("DELETE", "/api/jobs"));
  refreshJobs();
}

let jobTimer;
let doneBefore = "";
async function refreshJobs() {
  clearTimeout(jobTimer);
  jobs = (await api("GET", "/api/jobs").catch(() => null)) ?? jobs;
  renderJobs();
  const done = jobs.filter((j) => j.state === "done").map((j) => j.id).join();
  if (done !== doneBefore) {
    doneBefore = done;
    loadTracks();
  }
  jobTimer = setTimeout(refreshJobs, jobs.some(isActive) ? 1000 : 15000);
}

// --- Einstellungen ---------------------------------------------------------------------------

const DESIGNS = {
  auge: "Magisches Auge", kofferradio: "Kofferradio", kassette: "Kassette",
  plattencover: "Plattencover", anzeigetafel: "Anzeigetafel",
};
$("#designs").append(...Object.entries(DESIGNS).map(([id, name]) =>
  h("div", {},
    h("label", {},
      h("input", { type: "radio", name: "design", value: id, className: "sr" }),
      h("img", { src: `/static/designs/${id}/preview.png`, alt: "", width: 480, height: 304, loading: "lazy" }),
      h("span", {}, name)),
    h("a", { href: `/?design=${id}`, target: "_blank", "aria-label": `${name} ansehen` }, "Ansehen"))));

function showSettings() {
  $("#music-limits").textContent = `Höchstens ${length(cfg.max_music_seconds)} und ${cfg.max_upload_mb} MB pro Titel`;
  for (const el of document.querySelectorAll(".spot-limits")) {
    el.textContent = `Höchstens ${length(cfg.max_spot_seconds)} und ${cfg.max_upload_mb} MB`;
  }
  $("#jingle-plan").textContent = cfg.jingle_every_songs
    ? `Nach jeweils ${cfg.jingle_every_songs} Titeln läuft eine Ansage aus der Rotation.`
    : "Ansagen laufen zurzeit nur auf Knopfdruck.";
  $("#ad-plan").textContent = cfg.ads_every_minutes
    ? `Alle ${cfg.ads_every_minutes} Minuten läuft ein Block mit bis zu ${cfg.ads_per_block} Spots aus der Rotation.`
    : "Werbung läuft zurzeit nur auf Knopfdruck.";
  for (const input of $("#settings").querySelectorAll("input")) {
    if (input.type === "radio") input.checked = input.value === cfg[input.name];
    else input.value = input.dataset.factor ? cfg[input.name] / input.dataset.factor : cfg[input.name];
  }
}

$("#settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  const values = {};
  for (const input of event.target.querySelectorAll("input:not([type=radio]), input:checked")) {
    values[input.name] = input.type === "number" ? input.valueAsNumber * (input.dataset.factor ?? 1) : input.value;
  }
  const saved = await run(() => api("PUT", "/api/settings", values), "Einstellungen gespeichert");
  if (saved) {
    cfg = saved;
    showSettings();
  }
});

// --- Zugänge ---------------------------------------------------------------------------------

const date = (time) => new Date(time * 1000).toLocaleDateString("de");
const ROLES = { listener: "Hören", dj: "DJ", admin: "Admin" };

async function loadUsers() {
  const users = await run(() => api("GET", "/api/users"));
  if (users) $("#users").replaceChildren(...users.map(userRow));
}

function userRow(u) {
  return h("li", {},
    h("div", { className: "what" }, h("p", {}, u.name, u.id === me.id && " (du)"),
      !u.has_password && h("p", {}, u.devices.length ? "Zugang per Link" : "Zugang per Link, noch kein Gerät freigeschaltet")),
    h("select", {
      "aria-label": `Rolle von ${u.name}`,
      onchange: (e) => run(() => api("PATCH", `/api/users/${u.id}`, { role: e.target.value }), "Rolle geändert").then(loadUsers),
    }, Object.entries(ROLES).map(([value, label]) => h("option", { value, selected: value === u.role }, label))),
    h("div", { className: "actions" },
      u.role !== "admin" && h("button", { onclick: () => run(() => api("POST", `/api/users/${u.id}/invites`)).then((link) => link && showLink(link, u.name)) }, "Neuer Geräte-Link"),
      h("button", { onclick: () => changePassword(u) }, u.has_password ? "Passwort ändern" : "Passwort vergeben"),
      me.cert_auth && h("button", { onclick: () => issueCert(u) }, "Zertifikat erstellen"),
      u.id !== me.id && dangerButton("Löschen", "Wirklich löschen?", () =>
        run(() => api("DELETE", `/api/users/${u.id}`), `Zugang „${u.name}“ gelöscht`).then(loadUsers))),
    u.devices.length + u.invites.length > 0 && h("ul", { className: "certs" },
      u.devices.map((d) => h("li", {},
        h("span", {}, `${d.device}, zuletzt da ${ago(d.last_seen)}`),
        dangerButton("Sperren", "Wirklich sperren?", () =>
          run(() => api("DELETE", `/api/devices/${d.id}`), "Gerät gesperrt").then(loadUsers)))),
      u.invites.map((i) => h("li", {},
        h("span", {}, `Offener Link, gültig bis ${date(i.expires_at)}`),
        dangerButton("Zurückziehen", "Wirklich zurückziehen?", () =>
          run(() => api("DELETE", `/api/invites/${i.id}`), "Link zurückgezogen").then(loadUsers))))),
    me.cert_auth && u.certs.length > 0 && h("ul", { className: "certs" }, u.certs.map((c) =>
      h("li", {},
        h("span", {}, `Zertifikat „${c.label}“, gültig bis ${date(c.expires_at)}`),
        dangerButton("Sperren", "Wirklich sperren?", () =>
          run(() => api("DELETE", `/api/certs/${c.serial}`), "Zertifikat gesperrt").then(loadUsers))))));
}

function showLink({ path, expires_at }, name) {
  const link = location.origin + path;
  $("#link-title").textContent = `Link für ${name}`;
  $("#link-until").textContent = date(expires_at);
  $("#link-copy").textContent = "Kopieren";
  $("#link-copy").onclick = async () => {
    try {
      await navigator.clipboard.writeText(link);
      $("#link-copy").textContent = "Kopiert";
    } catch {
      $("#link").select(); // ohne HTTPS gibt es keinen Zugriff auf die Zwischenablage
    }
  };
  $("#link-share").hidden = !navigator.share;
  $("#link-share").onclick = () =>
    navigator.share({ title: live?.name, text: `Hör rein bei ${live?.name ?? "meinem Radio"}:`, url: link }).catch(() => {});
  dialog("#link-ready").then(loadUsers);
  $("#link").value = link; // dialog() leert das Formular
}

$("#new-invite").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const error = form.querySelector(".error");
  const name = form.elements.name.value.trim();
  error.textContent = "";
  try {
    showLink(await api("POST", "/api/invites", { name }), name);
    form.reset();
  } catch (e) {
    error.textContent = e.message;
  }
});

async function changePassword(u) {
  const password = await ask(`Passwort für ${u.name}`, "Neues Passwort (mindestens 8 Zeichen)", "Passwort ändern", { minlength: 8 });
  if (!password) return;
  // Das eigene Konto wird dabei abgemeldet; der nächste Aufruf führt zur Anmeldung.
  await run(() => api("PATCH", `/api/users/${u.id}`, { password }), `Passwort geändert, ${u.name} muss sich neu anmelden`);
  if (u.id === me.id) location.href = "/login?weiter=admin";
}

async function issueCert(u) {
  const label = await ask(`Zertifikat für ${u.name}`, "Für welches Gerät?", "Erstellen", { maxlength: 40 });
  if (!label) return;
  const cert = await run(() => api("POST", `/api/users/${u.id}/certs`, { label }));
  if (!cert) return;
  const bytes = Uint8Array.from(atob(cert.data), (c) => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: "application/x-pkcs12" }));
  h("a", { href: url, download: cert.file }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
  $("#cert-file").textContent = cert.file;
  $("#cert-password").textContent = cert.password;
  dialog("#cert-ready").then(loadUsers);
}

$("#new-user").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = event.target.querySelector(".error");
  error.textContent = "";
  try {
    const values = Object.fromEntries(new FormData(event.target));
    await api("POST", "/api/users", values);
    toast(`Zugang „${values.name}“ angelegt`);
    event.target.reset();
    loadUsers();
  } catch (e) {
    error.textContent = e.message;
  }
});

// --- Start -----------------------------------------------------------------------------------

showSettings();
showTab();
refreshLive().then(showTitle);
if (isAdmin) {
  refreshWishes();
  setInterval(refreshWishes, 5000);
}
loadTracks();
refreshJobs();
setInterval(refreshLive, 2500);
setInterval(tick, 1000);
setInterval(loadTracks, 60000);
