import { $, api, clock, DESIGNS, errorText, h, KIND } from "./common.js";

const me = await api("GET", "/api/me");
const isAdmin = me.role === "admin";
$("#who").textContent = `${me.name}, ${isAdmin ? "Admin" : "DJ"}`;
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
/** Speicherplatz wie „4,2 MB“ */
function bytes(n) {
  const units = ["KB", "MB", "GB", "TB"];
  let value = n / 1024;
  while (value >= 1000 && units.length > 1) {
    value /= 1024;
    units.shift();
  }
  return `${value.toLocaleString("de", { maximumFractionDigits: value < 10 ? 1 : 0 })} ${units[0]}`;
}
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

// Die Eingabetaste löst den ersten Absende-Knopf aus. Das soll „Speichern“ sein und nicht „Abbrechen“.
for (const button of document.querySelectorAll("dialog button[value=cancel]")) {
  button.type = "button";
  button.addEventListener("click", () => button.closest("dialog").close("cancel"));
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
  if (active.hash === "#/sets") loadSets();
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
  const state = await api("GET", "/api/live").catch((error) => {
    if (error.status === 403) location.replace("/"); // darf jetzt nur noch hören
    return null;
  });
  $("#lamp").classList.toggle("on", Boolean(state?.track));
  if (!state) {
    $("#live-meta").textContent = "Keine Verbindung zum Server";
    return;
  }
  if (isAdmin !== ("listeners" in state)) return location.reload(); // die Rolle wurde geändert
  if (isAdmin && live && (live.set !== state.set || (state.set && live.track?.id !== state.track?.id))) loadSets();
  live = { ...state, at: Date.now() };
  $("#live-title").textContent = state.track ? fullTitle(state.track) : "Sendepause";
  $("#skip").disabled = !state.track;
  $("#listeners").textContent = state.listener_names?.length
    ? `Gerade dabei: ${state.listener_names.join(", ")}`
    : "";
  tick();
  renderQueue();
  markCarts();
}

function tick() {
  if (!live) return;
  const people = isAdmin ? `, ${live.listeners} Hörer` : "";
  if (!live.track) {
    $("#live-meta").textContent = `Keine Musik in der Rotation${people}`;
    return;
  }
  const left = live.track.length - live.position - (Date.now() - live.at) / 1000;
  const over = (live.overlay ? `, darüber: ${live.overlay.title}` : "") + (live.set ? `, Set „${live.set}“` : "");
  $("#live-meta").textContent = `${KIND[live.track.kind]}, noch ${clock(left)}${over}${people}`;
}

let queueShown = "";
function renderQueue() {
  const key = JSON.stringify(live.queue);
  if (key === queueShown) return;
  queueShown = key;
  const top = live.queue.findIndex((q) => !q.planned);
  const rows = live.queue.map((q, i) =>
    h("li", {},
      h("div", { className: "what" },
        h("p", {}, fullTitle(q)),
        h("p", {}, [KIND[q.kind], clock(q.length), q.added_by_name ? `von ${q.added_by_name}` : q.planned && "nach Plan"].filter(Boolean).join(", "))),
      h("div", { className: "actions" },
        isAdmin && !q.planned && !(i === top && q.front) &&
          h("button", {
            onclick: () => run(() => api("POST", `/api/queue/${q.id}/first`), `„${q.title}“ läuft als Nächstes`).then(refreshLive),
          }, "Als Nächstes"),
        (isAdmin || q.added_by === me.id) &&
          h("button", {
            onclick: () => run(() => api("DELETE", `/api/queue/${q.id}`)).then(refreshLive),
          }, "Entfernen"))));
  $("#queue").replaceChildren(
    ...(rows.length ? rows : [h("li", { className: "dim" }, `Leer. Lieder kommen mit ${isAdmin ? "„Als Nächstes“ oder " : ""}„Einreihen“ hierher.`)]),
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
  const accept = (first) => settle(() => api("POST", `/api/wishes/${w.id}/accept`, { first }), accepted(w.title, first, !w.track));
  return h("li", {},
    h("div", { className: "what" }, h("p", {}, fullTitle(w)), h("p", {}, `von ${w.user_name}`, from),
      w.error && h("p", { className: "error" }, w.error)),
    w.state === "loading"
      ? h("p", { className: "dim" }, "Wird von YouTube geladen, läuft danach.")
      : h("div", { className: "actions" },
          ...(search
            ? [h("button", { onclick: () => findSong(w) }, "Annehmen …")]
            : [h("button", { onclick: () => accept(true) }, "Als Nächstes"), h("button", { onclick: () => accept(false) }, "Einreihen")]),
          h("button", { onclick: () => settle(() => api("POST", `/api/wishes/${w.id}/decline`), "Abgelehnt") }, "Ablehnen")));
}

const accepted = (title, first, loads) =>
  `„${title}“ ${loads ? "wird geladen und " : ""}${first ? `läuft ${loads ? "dann " : ""}als Nächstes` : loads ? "dann eingereiht" : "eingereiht"}`;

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
      h("div", { className: "actions" },
        h("button", { type: "button", disabled: x.too_long, onclick: () => takeSong(videoUrl(x.video), true) }, "Als Nächstes"),
        h("button", { type: "button", disabled: x.too_long, onclick: () => takeSong(videoUrl(x.video), false) }, "Einreihen")))));
}

async function takeSong(url, first) {
  $("#find-error").textContent = "";
  let state;
  try {
    ({ state } = await api("POST", `/api/wishes/${finding.id}/accept`, { url, first }));
  } catch (error) {
    $("#find-error").textContent = error.message;
    return;
  }
  toast(accepted(finding.title, first, state === "loading"));
  findBox.close();
  refreshWishes();
  refreshLive();
  refreshJobs();
}
$("#find-first").addEventListener("click", () => takeSong($("#find-url").value, true));
$("#find-last").addEventListener("click", () => takeSong($("#find-url").value, false));
$("#find-url").addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault(); // sonst schließt die Eingabetaste das Fenster
  takeSong(event.target.value, true);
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
  const path = mode === "next" ? `/api/queue/${track.id}?first=true` : `/api/live/${mode}/${track.id}`;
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
    loadStorage();
    loadPlans();
    loadSets();
    renderCarts();
    for (const kind of ["jingle", "ad"]) {
      const items = tracks.filter((t) => t.kind === kind);
      $(`#${kind}-list`).replaceChildren(
        ...(items.length ? items.map(trackRow) : [h("li", { className: "dim" }, "Noch nichts vorhanden.")]),
      );
    }
  }
}

/** Alle Lieder, in denen jedes Suchwort vorkommt. */
function findMusic(text) {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  return tracks.filter((t) => t.kind === "music" && words.every((w) => fullTitle(t).toLowerCase().includes(w)));
}
const byName = (a, b) => fullTitle(a).localeCompare(fullTitle(b), "de");

const SORT = { new: null, size: (a, b) => b.size - a.size, name: byName }; // vom Server kommen die neuesten zuerst

function renderTracks() {
  const music = findMusic("");
  const found = findMusic($("#search").value);
  const order = SORT[$("#sort").value];
  if (order) found.sort(order);
  const total = music.filter((t) => t.enabled).reduce((sum, t) => sum + t.length, 0);
  $("#pool-size").textContent = `${music.length} Titel, ${length(total)} in Rotation`;
  const empty = $("#search").value.trim() ? "Kein Treffer." : "Noch keine Musik. Lade oben die ersten Titel hoch, dann geht der Sender los.";
  $("#tracks").replaceChildren(
    ...(found.length ? found.slice(0, visible).map(trackRow) : [h("li", { className: "dim" }, empty)]),
  );
  $("#more").hidden = found.length <= visible;
}
for (const field of ["#search", "#sort"]) {
  $(field).addEventListener("input", () => {
    visible = PAGE;
    renderTracks();
  });
}
$("#more").addEventListener("click", () => {
  visible += PAGE;
  renderTracks();
});

async function loadStorage() {
  const s = await api("GET", "/api/storage").catch(() => null);
  if (!s) return;
  const parts = [
    ["music", "Lieder", s.music],
    ["spots", "Ansagen und Werbung", s.spots],
    ["other", "Anderes auf dem Server", Math.max(0, s.total - s.free - s.music - s.spots)],
    ["free", "Frei", s.free],
  ];
  const songs = tracks.filter((t) => t.kind === "music" && t.size).length;
  const more = songs && Math.floor((s.free - s.reserve) / (s.music / songs));
  const full = s.free < s.reserve;
  $("#storage").replaceChildren(
    h("div", { className: "row" },
      h("h2", {}, "Speicherplatz"),
      full
        ? h("p", { className: "error" }, `Zu wenig Platz: Neue Titel sind erst wieder möglich, wenn mindestens ${bytes(s.reserve)} frei sind.`)
        : more > 0 && h("p", { className: "dim" }, `Noch Platz für etwa ${Number(more.toPrecision(2)).toLocaleString("de")} Lieder`)),
    h("div", { className: "bar", "aria-hidden": "true" }, parts.filter(([, , size]) => size).map(([id, name, size]) => {
      const part = h("span", { className: id, title: `${name}: ${bytes(size)}` });
      part.style.flexGrow = size / s.total;
      return part;
    })),
    h("ul", { className: "legend" }, parts.map(([id, name, size]) =>
      h("li", {}, h("i", { className: id }), `${name} `, h("strong", {}, bytes(size))))),
  );
  $("#storage").hidden = false;
}

function trackRow(t) {
  const mine = isAdmin || (t.kind === "music" && t.added_by === me.id);
  const patch = (changes, done) => run(() => api("PATCH", `/api/tracks/${t.id}`, changes), done).then(loadTracks);
  return h("li", {},
    h("div", { className: t.enabled ? "what" : "what off" },
      h("p", {}, fullTitle(t)),
      h("p", {}, [t.cut && "gekürzt", t.last_played ? `lief ${ago(t.last_played)}` : "noch nie gelaufen", t.kind !== "music" && t.play_count > 0 && `insgesamt ${t.play_count}-mal`, t.added_by_name && `von ${t.added_by_name}`].filter(Boolean).join(", "))),
    h("div", { className: "time" }, h("p", {}, clock(t.length)), isAdmin && h("p", {}, bytes(t.size))),
    mine && h("label", { className: "rotation" },
      h("input", { type: "checkbox", checked: Boolean(t.enabled), onchange: (e) => patch({ enabled: e.target.checked }) }),
      "in Rotation"),
    h("div", { className: "actions" },
      h("button", { onclick: (e) => togglePreview(t, e.currentTarget), "data-preview": t.id }, "Vorhören"),
      isAdmin && t.kind === "music" &&
        h("button", { onclick: () => run(() => api("POST", `/api/queue/${t.id}?first=true`), `„${t.title}“ läuft als Nächstes`).then(refreshLive) }, "Als Nächstes"),
      h("button", { onclick: () => run(() => api("POST", `/api/queue/${t.id}`), `„${t.title}“ eingereiht`).then(refreshLive) }, "Einreihen"),
      t.kind !== "music" && h("button", { onclick: () => editPlan({ track_id: t.id }) }, "Planen"),
      mine && h("button", {
        onclick: async () => {
          const values = await dialog("#edit-track", { title: t.title, artist: t.artist });
          if (values) patch(values, "Gespeichert");
        },
      }, "Bearbeiten"),
      mine && h("button", { onclick: () => cutTrack(t) }, "Kürzen"),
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

for (const box of document.querySelectorAll(".days")) {
  box.append(...DAYS.map((day, i) =>
    h("label", {}, h("input", { type: "checkbox", name: "days", value: i }), h("span", {}, day))));
}

/** Blendet je nach Auswahl bei „Wann?“ die passenden Felder ein. */
function showWhen(form) {
  const { when, date } = form.elements;
  for (const el of form.querySelectorAll("[data-when]")) el.hidden = !el.dataset.when.split(" ").includes(when.value);
  date.required = when.value === "date";
}
const chosenDays = (form) => [...form.elements.days].filter((box) => box.checked).map((box) => Number(box.value));

function dayNames(days) {
  const key = days.join("");
  if (key === "0123456") return "Täglich";
  if (key === "01234") return "Mo bis Fr";
  return days.map((d) => DAYS[d]).join(", ");
}

/** Die Zeiten kommen in der Uhr des Servers und werden so angezeigt, wie sie sind. */
const day = (iso) => new Date(`${iso.slice(0, 10)}T12:00`).toLocaleDateString("de", { weekday: "short", day: "numeric", month: "long", year: "numeric" });

function checkClock(serverTime) {
  const drift = Math.abs(new Date(serverTime) - Date.now()) / 60000;
  for (const el of document.querySelectorAll(".server-clock")) {
    el.textContent = drift > 3
      ? `Die Uhr des Servers zeigt ${serverTime.slice(11)} Uhr. Nach ihr richtet sich der Plan. Die Zeitzone steht in der Datei .env unter TZ.`
      : "";
  }
}

async function loadPlans() {
  const plan = await api("GET", "/api/schedules").catch(() => null);
  if (!plan) return;
  checkClock(plan.server_time);
  const rows = plan.entries.map((p) => {
    const bySong = p.rule !== "time";
    const what = bySong
      ? `Immer ${p.rule === "before" ? "vor" : "nach"} „${fullTitle({ title: p.song_title, artist: p.song_artist })}“`
      : `${p.date ? day(p.date) : dayNames(p.days)} um ${p.time} Uhr, ${PLAN_MODES[p.mode]}`;
    const next = bySong ? "" : !p.next_run ? ", vorbei" : p.date ? "" : `, nächstes Mal ${day(p.next_run)}`;
    return h("li", {},
      h("div", { className: bySong || p.next_run ? "what" : "what off" }, h("p", {}, p.title), h("p", {}, what + next)),
      h("div", { className: "actions" },
        h("button", { onclick: () => editPlan(p) }, "Bearbeiten"),
        dangerButton("Löschen", "Wirklich löschen?", () =>
          run(() => api("DELETE", `/api/schedules/${p.id}`), "Termin gelöscht").then(loadPlans))));
  });
  $("#plan-list").replaceChildren(...(rows.length ? rows : [h("li", { className: "dim" }, "Noch nichts geplant.")]));
}

const isBySong = (when) => when === "before" || when === "after";

function showPlanFields() {
  const { when, mode: how, time } = planForm.elements;
  showWhen(planForm);
  time.required = !isBySong(when.value);
  $("#plan-mode-hint").textContent = PLAN_HINTS[how.value];
}
planForm.addEventListener("change", showPlanFields);

function listPlanSongs() {
  const select = planForm.elements.song_id;
  const chosen = select.value || String(planEntry.song_id ?? "");
  const found = findMusic($("#plan-search").value).sort(byName);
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
  const { track_id, when, days, date, time, mode: how, song_id } = planForm.elements;
  track_id.replaceChildren(...groups.map(([label, items]) =>
    h("optgroup", { label }, items.map((t) => h("option", { value: t.id }, t.title)))));
  if (entry.track_id) track_id.value = entry.track_id;
  when.value = isBySong(entry.rule) ? entry.rule : entry.date ? "date" : "days";
  for (const box of days) box.checked = !entry.days?.length || entry.days.includes(Number(box.value));
  date.value = entry.date ?? "";
  time.value = entry.time ?? "";
  how.value = entry.mode ?? "over";
  song_id.replaceChildren();
  listPlanSongs();
  showPlanFields();
  planBox.showModal();
}
$("#add-plan").addEventListener("click", () => editPlan({}));
$("#plan-cancel").addEventListener("click", () => planBox.close());

planForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const { track_id, when, date, time, mode: how, song_id } = planForm.elements;
  const body = { track_id: Number(track_id.value), rule: isBySong(when.value) ? when.value : "time" };
  if (isBySong(when.value)) body.song_id = Number(song_id.value) || null;
  else Object.assign(body, { time: time.value, mode: how.value });
  if (when.value === "days") body.days = chosenDays(planForm);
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

// --- Sets ------------------------------------------------------------------------------------

const setBox = $("#edit-set");
const setForm = setBox.querySelector("form");
let setEntry = {};
let setSongs = []; // IDs in der Reihenfolge des Sets

async function loadSets() {
  const data = await api("GET", "/api/sets").catch(() => null);
  if (!data) return;
  checkClock(data.server_time);
  $("#set-list").replaceChildren(
    ...(data.entries.length ? data.entries.map(setRow) : [h("li", { className: "dim" }, "Noch keine Sets.")]),
  );
}

const duration = (minutes) =>
  [minutes >= 60 && `${Math.floor(minutes / 60)} Std.`, minutes % 60 && `${minutes % 60} Min.`].filter(Boolean).join(" ");
const songCount = (n) => (n === 1 ? "1 Lied" : `${n} Lieder`);

function setRow(s) {
  const act = (action, done) => run(action, done).then(() => Promise.all([loadSets(), refreshLive()]));
  const timing = !s.time ? "Nur per Knopf"
    : `${s.date ? day(s.date) : dayNames(s.days)} ${s.until ? `von ${s.time} bis ${s.until}` : `ab ${s.time}`} Uhr`;
  const state = s.running && s.ends_at ? `läuft bis etwa ${s.ends_at.slice(11)} Uhr`
    : s.running ? `läuft gerade, ${s.played} von ${s.track_ids.length} gespielt`
    : !s.time ? "" : !s.next_run ? "vorbei" : s.date ? "" : `nächstes Mal ${day(s.next_run)}`;
  const count = s.track_ids.length;
  return h("li", {},
    h("div", { className: s.running || s.next_run || !s.time ? "what" : "what off" },
      h("p", {}, s.name, s.running && h("span", { className: "badge" }, "läuft")),
      h("p", {}, [timing, s.minutes && duration(s.minutes), s.shuffle && "gemischt", state].filter(Boolean).join(", ")),
      count ? h("p", {}, [`${songCount(count)}, ${length(s.length)}`, s.intro && `Ansage „${s.intro}“`, s.pure && "ohne Werbung und andere Ansagen"].filter(Boolean).join(", ")) : h("p", { className: "error" }, "Alle Lieder dieses Sets wurden gelöscht.")),
    h("div", { className: "actions" },
      s.running
        ? h("button", { onclick: () => act(() => api("POST", `/api/sets/${s.id}/stop`), `„${s.name}“ beendet, der laufende Titel spielt zu Ende`) }, "Beenden")
        : h("button", { disabled: !count, onclick: () => act(() => api("POST", `/api/sets/${s.id}/start`), `„${s.name}“ beginnt nach dem laufenden Titel`) }, "Jetzt starten"),
      h("button", { onclick: () => editSet(s) }, "Bearbeiten"),
      dangerButton("Löschen", "Wirklich löschen?", () =>
        act(() => api("DELETE", `/api/sets/${s.id}`), `Set „${s.name}“ gelöscht`))));
}

function renderSetSongs() {
  const songs = setSongs.map((id) => tracks.find((t) => t.id === id)).filter(Boolean);
  const total = songs.reduce((sum, t) => sum + t.length, 0);
  $("#set-size").textContent = songs.length ? `${songCount(songs.length)}, ${length(total)}` : "Noch leer. Füge Lieder aus dem Musikpool hinzu.";
  $("#set-songs").replaceChildren(...songs.map((t) =>
    h("li", { "data-id": t.id },
      h("button", {
        type: "button", className: "grip", "aria-label": `${t.title} verschieben, mit den Pfeiltasten hoch und runter`,
        onpointerdown: dragSong, onkeydown: nudgeSong,
      }),
      h("p", { className: "what" }, fullTitle(t)),
      h("span", { className: "time" }, clock(t.length)),
      h("button", {
        type: "button", "aria-label": `${t.title} aus dem Set nehmen`,
        onclick: () => {
          setSongs = setSongs.filter((id) => id !== t.id);
          renderSetSongs();
          renderSetPool();
        },
      }, "Entfernen"))));
  showSetFields();
}

const readOrder = () => (setSongs = [...$("#set-songs").children].map((li) => Number(li.dataset.id)));

/** Ziehen mit Maus oder Finger. */
function dragSong(event) {
  event.preventDefault();
  const grip = event.currentTarget;
  const row = grip.closest("li");
  const list = row.parentElement;
  grip.setPointerCapture(event.pointerId);
  row.classList.add("dragging");
  const move = (e) => {
    const box = list.getBoundingClientRect();
    if (e.clientY < box.top + 24) list.scrollTop -= 12;
    if (e.clientY > box.bottom - 24) list.scrollTop += 12;
    const middle = (li) => li.getBoundingClientRect().top + li.offsetHeight / 2;
    // Die Nachbarn rücken, nicht die Zeile selbst: Sonst verliert der Griff den Zeiger.
    for (let li; (li = row.previousElementSibling) && e.clientY < middle(li); ) row.after(li);
    for (let li; (li = row.nextElementSibling) && e.clientY > middle(li); ) row.before(li);
  };
  const drop = () => {
    grip.removeEventListener("pointermove", move);
    row.classList.remove("dragging");
    readOrder();
  };
  grip.addEventListener("pointermove", move);
  grip.addEventListener("lostpointercapture", drop, { once: true });
}

function nudgeSong(event) {
  const row = event.currentTarget.closest("li");
  if (event.key === "ArrowUp") row.previousElementSibling?.before(row);
  else if (event.key === "ArrowDown") row.nextElementSibling?.after(row);
  else return;
  event.preventDefault();
  event.currentTarget.focus();
  row.scrollIntoView({ block: "nearest" });
  readOrder();
}

const SET_POOL = 50;
function renderSetPool() {
  const found = findMusic($("#set-search").value).filter((t) => !setSongs.includes(t.id)).sort(byName);
  const add = (songs) => {
    setSongs.push(...songs.map((t) => t.id));
    renderSetSongs();
    renderSetPool();
  };
  $("#set-pool").replaceChildren(...found.slice(0, SET_POOL).map((t) =>
    h("li", {}, h("p", { className: "what" }, fullTitle(t)), h("span", { className: "time" }, clock(t.length)),
      h("button", { type: "button", "aria-label": `${t.title} hinzufügen`, onclick: () => add([t]) }, "Hinzufügen"))));
  if (!found.length) {
    $("#set-pool").append(h("li", { className: "dim" }, tracks.some((t) => t.kind === "music") ? "Kein weiterer Treffer." : "Noch keine Musik im Pool."));
  }
  $("#set-add-all").hidden = found.length < 2;
  $("#set-add-all").textContent = `Alle ${found.length} hinzufügen`;
  $("#set-add-all").onclick = () => add(found);
}
$("#set-search").addEventListener("input", renderSetPool);
for (const id of ["#set-search", "#plan-search"]) {
  $(id).addEventListener("keydown", (event) => event.key === "Enter" && event.preventDefault());
}

function showSetFields() {
  const { when, time, ending, until, shuffle } = setForm.elements;
  showWhen(setForm);
  const planned = when.value !== "never";
  const byClock = [...ending.options].find((o) => o.value === "until");
  byClock.hidden = byClock.disabled = !planned; // ohne Beginn gibt es nur eine Dauer
  if (!planned && ending.value === "until") ending.value = "minutes";
  time.required = planned;
  until.required = ending.value === "until";
  $("#set-until").hidden = ending.value !== "until";
  $("#set-minutes").hidden = ending.value !== "minutes";
  const endsAfter = (seconds) =>
    new Date(new Date(`2026-01-01T${time.value}`).getTime() + seconds * 1000).toTimeString().slice(0, 5);
  let hint = "";
  if (ending.value === "once") {
    const total = tracks.filter((t) => setSongs.includes(t.id)).reduce((sum, t) => sum + t.length, 0);
    if (planned && time.value && total) hint = `Dauert ohne Ansagen und Werbung bis etwa ${endsAfter(total)} Uhr.`;
  } else {
    if (planned && time.value && ending.value === "minutes" && setMinutes()) hint = `Läuft bis ${endsAfter(setMinutes() * 60)} Uhr. `;
    hint += shuffle.value
      ? "Jedes Lied kommt einmal dran, dann wird neu gemischt. Der letzte Titel läuft zu Ende."
      : "Nach dem letzten Lied geht es wieder von vorn los. Der letzte Titel läuft zu Ende.";
  }
  $("#set-hint").textContent = hint;
}
const setMinutes = () => Number(setForm.elements.hours.value) * 60 + Number(setForm.elements.minutes.value);
setForm.addEventListener("change", showSetFields);

function fillIntros(chosen) {
  const spots = tracks.filter((t) => t.kind !== "music").sort((a, b) => (a.kind < b.kind) - (a.kind > b.kind) || byName(a, b));
  $("#set-intro").replaceChildren(h("option", { value: "" }, "keine"), ...spots.map((t) =>
    h("option", { value: t.id }, `${fullTitle(t)} (${KIND[t.kind]}, ${clock(t.length)})`)));
  $("#set-intro").value = chosen && spots.some((t) => t.id === chosen) ? chosen : "";
}

/** Lädt eine Ansage nur für dieses Set hoch: Sie kommt nicht in die Rotation. */
$("#intro-file").addEventListener("change", async (event) => {
  const [file] = event.target.files;
  event.target.value = "";
  if (!file) return;
  const entry = setEntry;
  const say = (text, bad) => {
    $("#intro-state").textContent = text;
    $("#intro-state").className = bad ? "error" : "dim";
  };
  const save = setForm.querySelector("button.solid");
  save.disabled = true;
  say("Wird hochgeladen …");
  try {
    const response = await fetch(`/api/upload?${new URLSearchParams({ filename: file.name, kind: "jingle" })}`, { method: "POST", body: file });
    if (!response.ok) throw new Error(errorText(await response.text()));
    const { job: id } = await response.json();
    let job;
    do {
      await new Promise((resolve) => setTimeout(resolve, 400));
      job = (await api("GET", "/api/jobs")).find((j) => j.id === id);
    } while (job && isActive(job));
    if (!job?.track_id) throw new Error(job?.error || "Die Ansage ist nicht angekommen.");
    if (job.state === "done") await api("PATCH", `/api/tracks/${job.track_id}`, { enabled: false });
    await loadTracks();
    if (!tracks.some((t) => t.id === job.track_id && t.kind !== "music")) throw new Error("Diese Datei ist schon als Lied im Musikpool.");
    if (entry === setEntry) fillIntros(job.track_id);
    say(job.state === "done" ? "Ist da und läuft nur in diesem Set." : "War schon da und ist ausgewählt.");
  } catch (error) {
    say(error.message, true);
  } finally {
    save.disabled = false;
  }
});

function editSet(entry) {
  setEntry = entry;
  setSongs = [...(entry.track_ids ?? [])];
  setForm.reset();
  setForm.querySelector(".error").textContent = "";
  $("#set-title").textContent = entry.id ? "Set bearbeiten" : "Set anlegen";
  const { name, when, days, date, time, until, ending, hours, minutes, mode: how, shuffle, pure } = setForm.elements;
  name.value = entry.name ?? "";
  when.value = entry.id && !entry.time ? "never" : entry.date ? "date" : "days";
  for (const box of days) box.checked = !entry.days?.length || entry.days.includes(Number(box.value));
  date.value = entry.date ?? "";
  time.value = entry.time ?? "";
  until.value = entry.until ?? "";
  ending.value = entry.until ? "until" : entry.id && !entry.minutes ? "once" : "minutes";
  hours.value = Math.floor((entry.minutes ?? 120) / 60);
  minutes.value = (entry.minutes ?? 120) % 60;
  how.value = entry.mode ?? "next";
  shuffle.value = (entry.shuffle ?? true) ? "1" : "";
  pure.checked = Boolean(entry.pure);
  fillIntros(entry.intro_id);
  $("#intro-state").textContent = "";
  renderSetSongs();
  renderSetPool();
  setBox.showModal();
}
$("#add-set").addEventListener("click", () => editSet({}));
$("#set-cancel").addEventListener("click", () => setBox.close());

setForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const { name, when, date, time, until, ending, mode: how, shuffle, intro, pure } = setForm.elements;
  const body = {
    name: name.value, track_ids: setSongs, mode: how.value, shuffle: Boolean(shuffle.value),
    intro_id: Number(intro.value) || null, pure: pure.checked,
  };
  if (when.value !== "never") body.time = time.value;
  if (when.value === "days") body.days = chosenDays(setForm);
  if (when.value === "date") body.date = date.value;
  if (ending.value === "until") body.until = until.value;
  if (ending.value === "minutes") body.minutes = setMinutes();
  try {
    await api(setEntry.id ? "PUT" : "POST", `/api/sets${setEntry.id ? `/${setEntry.id}` : ""}`, body);
    setBox.close();
    toast("Set gespeichert");
    loadSets();
  } catch (error) {
    setForm.querySelector(".error").textContent = error.message;
  }
});

// --- Doppelte Lieder -------------------------------------------------------------------------

const checkBox = $("#check");
const KINDS = {
  same: "Dieselbe Aufnahme.",
  partly: "Klingt über längere Strecken gleich, zum Beispiel eine gekürzte Fassung. Hör am besten hinein.",
  name: "Gleicher Name, aber andere Aufnahme, zum Beispiel live oder aus einem anderen Video. Hör am besten hinein.",
};

$("#start-check").addEventListener("click", async () => {
  $("#start-check").disabled = true;
  checkBox.hidden = false;
  checkBox.replaceChildren(h("h1", {}, "Doppelte Lieder"), h("p", { className: "dim" }, "Wird geprüft …"));
  await run(() => api("POST", "/api/check"));
  await followCheck();
  $("#start-check").disabled = false;
});

async function followCheck() {
  for (;;) {
    const status = await run(() => api("GET", "/api/check"));
    if (!status || status.state === "error") {
      checkBox.replaceChildren(h("h1", {}, "Doppelte Lieder"), h("p", { className: "error" }, "Die Prüfung ist fehlgeschlagen. Details stehen im Container-Log."));
      return;
    }
    if (status.state === "done") {
      renderCheck(status);
      return;
    }
    if (status.total) {
      checkBox.replaceChildren(h("h1", {}, "Doppelte Lieder"),
        h("p", { className: "dim" }, `${status.done} von ${status.total} Titeln angehört. Beim ersten Mal dauert das ein paar Minuten, die Sendung läuft normal weiter.`),
        h("progress", { max: status.total, value: status.done }));
    }
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
}

const refreshCheck = () => Promise.all([api("GET", "/api/check").then(renderCheck).catch(() => {}), loadTracks(), refreshLive()]);
const titles = (n) => (n === 1 ? "1 Titel" : `${n} Titel`);

/** Was mit einer Gruppe passieren soll: Jeder gelöschte Titel wird durch seinen Zwilling ersetzt. */
function decision(group) {
  const kept = group.tracks.filter((t) => t.keep);
  const heir = (t) => (kept.find((k) => k.recording === t.recording) ?? kept[0]).id;
  return {
    keep: kept.map((t) => t.id),
    drop: Object.fromEntries(group.tracks.filter((t) => !t.keep).map((t) => [t.id, heir(t)])),
  };
}

function renderCheck({ groups, names, tracks: count }) {
  const sure = groups.filter((g) => g.kind === "same");
  const extra = sure.reduce((sum, g) => sum + g.tracks.filter((t) => !t.keep).length, 0);
  checkBox.replaceChildren(
    h("div", { className: "row" },
      h("h1", {}, "Doppelte Lieder"),
      sure.length > 1 && dangerButton(`Alle gleichen Aufnahmen aufräumen (${titles(extra)} löschen)`, `Wirklich ${titles(extra)} löschen?`, () =>
        run(() => api("POST", "/api/check/resolve", sure.map(decision)), `${titles(extra)} gelöscht`).then(refreshCheck)),
      h("button", { className: "close", onclick: () => (checkBox.hidden = true) }, "Schließen")),
    h("p", { className: "dim" }, groups.length
      ? "Der beste Titel ist jeweils zum Behalten vorgeschlagen. Gelöschte Titel werden in Sets, Sendeplan und Warteschlange durch den behaltenen ersetzt."
      : `Nichts doppelt. ${titles(count)} verglichen.`),
    ...groups.map(groupBox),
    ...(names.length ? [
      h("div", { className: "row" }, h("h2", {}, "Namen aufräumen"),
        names.length > 1 && h("button", {
          onclick: () => run(async () => {
            for (const n of names) await rename(n);
          }, `${names.length} Namen angepasst`).then(refreshCheck),
        }, `Alle ${names.length} übernehmen`)),
      h("ul", { className: "list" }, names.map(nameRow)),
    ] : []),
  );
}

const rename = (n) => api("PATCH", `/api/tracks/${n.id}`, { artist: n.artist, title: n.title });

function nameRow(n) {
  return h("li", {},
    h("div", { className: "what" }, h("p", {}, fullTitle(n)), h("p", {}, `bisher „${n.old}“`)),
    h("div", { className: "actions" },
      h("button", { onclick: () => run(() => rename(n), "Name angepasst").then(refreshCheck) }, "Übernehmen"),
      h("button", { onclick: () => run(() => api("POST", `/api/check/names/${n.id}/fine`)).then(refreshCheck) }, "So lassen")));
}

function groupBox(group) {
  const footer = h("div", { className: "row" });
  const best = group.tracks[0];
  const names = new Set(group.tracks.map(fullTitle));
  const showFooter = () => {
    const { keep, drop } = decision(group.tracks.some((t) => t.keep) ? group : { tracks: [] });
    const count = Object.keys(drop).length;
    const resolve = (done) => run(() => api("POST", "/api/check/resolve", [{ keep, drop }]), done).then(refreshCheck);
    footer.replaceChildren(
      !keep.length ? h("p", { className: "error" }, "Mindestens ein Titel muss bleiben.")
        : count ? dangerButton(`${titles(count)} löschen`, "Wirklich löschen?", () => resolve(`${titles(count)} gelöscht`))
          : h("button", { onclick: () => resolve("Bleibt so und wird nicht mehr vorgeschlagen") }, "Alle behalten"));
  };
  const row = (t) => {
    const li = h("li", { className: t.keep ? "" : "drop-it" },
      h("label", { className: "rotation" },
        h("input", {
          type: "checkbox", checked: t.keep,
          onchange: (e) => {
            t.keep = e.target.checked;
            li.classList.toggle("drop-it", !t.keep);
            showFooter();
          },
        }), "Behalten"),
      h("div", { className: "what" },
        names.size > 1 && h("p", {}, fullTitle(t)),
        h("p", { className: "facts" }, [
          clock(t.length), bytes(t.size), t.format, t.youtube ? "von YouTube" : "hochgeladen",
          t.play_count ? `lief ${t.play_count}-mal` : "lief noch nie", !t.enabled && "nicht in Rotation",
          t.sets.length && `im Set ${t.sets.map((s) => `„${s}“`).join(", ")}`, t.spots && "mit eigener Ansage",
        ].filter(Boolean).join(", "))),
      h("div", { className: "actions" },
        h("button", { onclick: (e) => togglePreview(t, e.currentTarget), "data-preview": t.id }, "Vorhören")));
    return li;
  };
  showFooter();
  return h("section", { className: "twins" },
    h("h2", {}, names.size > 1 ? fullTitle(group.tracks.find((t) => t.artist) ?? best) : fullTitle(best)),
    h("p", { className: "dim" }, KINDS[group.kind]),
    h("ul", { className: "list" }, group.tracks.map(row)), footer);
}

const player = $("#preview");
function togglePreview(track, button) {
  const same = player.dataset.track === String(track.id) && !player.paused;
  player.pause();
  for (const b of document.querySelectorAll("[data-preview]")) b.textContent = "Vorhören";
  if (same) return;
  player.dataset.track = track.id;
  const cut = tracks.find((t) => t.id === track.id)?.cut;
  player.src = `/api/tracks/${track.id}/audio${cut ? `#t=${cut}` : ""}`;
  button.textContent = "Stopp";
  player.play().catch((error) => {
    if (error.name === "AbortError") return;
    button.textContent = "Vorhören";
    toast("Dieses Format kann der Browser nicht vorspielen. Im Radio läuft es trotzdem.", true);
  });
}
// Gekürzte Titel enden vor dem Dateiende, der Browser hält dann nur an.
player.addEventListener("pause", () => {
  if (!player.paused) return;
  for (const b of document.querySelectorAll("[data-preview]")) b.textContent = "Vorhören";
});

// --- Kürzen ----------------------------------------------------------------------------------

const cutBox = $("#cut-track");
const wave = $("#wave");
const MIN_CUT = 1; // wie in rotation.py
let cutting = null; // { id, duration, ends, whole, bars, at }

/** 83.25 -> „1:23,3“ und zurück */
function exact(seconds) {
  const tenths = Math.round(seconds * 10);
  return `${Math.floor(tenths / 600)}:${String(Math.floor(tenths / 10) % 60).padStart(2, "0")},${tenths % 10}`;
}
function parseExact(text) {
  const parts = text.trim().replace(",", ".").split(":");
  if (parts.length > 2 || parts.some((p) => !/^\d+(\.\d*)?$/.test(p))) return NaN;
  return parts.reduce((sum, p) => sum * 60 + Number(p), 0);
}

$("#cut-edges").append(...[["Anfang", 0], ["Ende", 1]].map(([name, which]) => {
  const nudge = (by) => moveEdge(which, cutting.ends[which] + by);
  return h("div", { className: "edge" },
    h("label", {}, h("span", {}, name), h("input", {
      type: "text", inputMode: "text", autocomplete: "off", "data-edge": which,
      onchange: (e) => moveEdge(which, parseExact(e.target.value)),
      onkeydown: (e) => {
        if (e.key !== "Enter") return;
        e.preventDefault(); // erst übernehmen und ansehen, gespeichert wird mit dem Knopf
        moveEdge(which, parseExact(e.target.value));
      },
    })),
    h("button", { type: "button", onclick: () => nudge(-0.5), "aria-label": `${name} eine halbe Sekunde früher` }, "−"),
    h("button", { type: "button", onclick: () => nudge(0.5), "aria-label": `${name} eine halbe Sekunde später` }, "+"),
    h("button", {
      type: "button", className: "hear", "data-hear": which,
      onclick: () => hear(which ? Math.max(cutting.ends[0], cutting.ends[1] - 8) : cutting.ends[0], which),
    }, "Anhören"));
}));

function moveEdge(which, to) {
  const { ends, duration } = cutting;
  if (Number.isFinite(to)) {
    const [low, high] = which ? [Math.min(ends[0] + MIN_CUT, duration), duration] : [0, Math.max(0, ends[1] - MIN_CUT)];
    ends[which] = Math.min(high, Math.max(low, to));
    player.pause();
  }
  drawCut();
}

function drawCut() {
  const { ends, whole, duration, bars } = cutting;
  ["start", "end"].forEach((name, i) => (cutBox.querySelector(`[name=${name}]`).value = ends[i]));
  for (const input of cutBox.querySelectorAll("[data-edge]")) input.value = exact(ends[input.dataset.edge]);
  for (const [i, name] of ["start", "end"].entries()) {
    cutBox.querySelector(`[name=${name}]`).setAttribute("aria-valuetext", `${exact(ends[i])} Minuten`);
  }
  const full = whole[1] - whole[0];
  const isWhole = ends.every((end, i) => Math.abs(end - whole[i]) < 0.1);
  $("#cut-result").textContent = isWhole
    ? `Läuft ganz: ${length(full)}`
    : `Läuft dann ${clock(ends[1] - ends[0])} statt ${length(full)}`;
  $("#cut-whole").hidden = isWhole;

  const canvas = wave.querySelector("canvas");
  const [width, height] = [canvas.clientWidth, canvas.clientHeight];
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const color = getComputedStyle(wave);
  const count = Math.min(bars.length, Math.floor(width / 3));
  for (let i = 0; i < count; i++) {
    const part = bars.slice(Math.floor((i * bars.length) / count), Math.floor(((i + 1) * bars.length) / count));
    const tall = Math.max(2, (Math.max(...part) / 100) * height);
    const second = ((i + 0.5) / count) * duration;
    ctx.fillStyle = second >= ends[0] && second <= ends[1] ? color.getPropertyValue("--green") : color.getPropertyValue("--line");
    ctx.fillRect((i * width) / count, (height - tall) / 2, width / count - 1, tall);
  }
}

function hear(at, which) {
  const button = cutBox.querySelector(`[data-hear="${which}"]`);
  const stop = button?.textContent === "Stopp";
  player.pause();
  resetHear();
  if (stop) return;
  const [start, end] = cutting.ends;
  cutting.at = at;
  player.dataset.track = "";
  player.src = `/api/tracks/${cutting.id}/excerpt?${new URLSearchParams({ at, start, end })}`;
  if (button) button.textContent = "Stopp";
  player.play().then(followHead, (error) => {
    if (error.name === "AbortError") return;
    resetHear();
    toast("Diese Stelle lässt sich gerade nicht abspielen.", true);
  });
}
function resetHear() {
  for (const b of cutBox.querySelectorAll("[data-hear]")) b.textContent = "Anhören";
  $("#wave-head").hidden = true;
}
player.addEventListener("pause", () => player.paused && resetHear());

function followHead() {
  if (player.paused || !cutting) return;
  const head = $("#wave-head");
  head.hidden = false;
  head.style.setProperty("--at", Math.min(1, (cutting.at + player.currentTime) / cutting.duration));
  requestAnimationFrame(followHead);
}

wave.addEventListener("input", ({ target }) => moveEdge(target.name === "end" ? 1 : 0, Number(target.value)));
wave.querySelector("canvas").addEventListener("click", (event) => {
  const share = event.offsetX / event.target.clientWidth;
  hear(Math.min(cutting.duration - 0.5, Math.max(0, share * cutting.duration)));
});
$("#cut-whole").addEventListener("click", () => {
  cutting.ends = [...cutting.whole];
  player.pause();
  drawCut();
});
new ResizeObserver(() => cutting && drawCut()).observe(wave);
cutBox.addEventListener("close", () => player.pause());

async function cutTrack(t) {
  player.pause();
  const found = await run(() => api("GET", `/api/tracks/${t.id}/waveform`));
  if (!found) return;
  $("#cut-name").textContent = fullTitle(t);
  const done = dialog("#cut-track");
  for (const input of wave.querySelectorAll("input")) input.max = found.duration;
  cutting = { id: t.id, ...found };
  drawCut();
  const saved = await done;
  const [start, end] = cutting.ends;
  cutting = null;
  if (!saved) return;
  const whole = [start, end].every((edge, i) => Math.abs(edge - found.whole[i]) < 0.1);
  await run(() => api("PUT", `/api/tracks/${t.id}/cut`, { start, end }),
    whole ? `„${t.title}“ läuft ganz` : `„${t.title}“ läuft ab jetzt ${length(end - start)}`);
  loadTracks();
}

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
          h("div", { className: "what" }, h("p", {}, j.label), j.error && h("p", { className: "error" }, j.error), j.note && h("p", { className: "note" }, j.note)),
          isActive(j) && typeof j.progress === "number" && h("progress", { max: 100, value: j.progress }),
          j.state !== "error" && h("span", { className: j.state === "done" ? "ok" : "dim" },
            STATE[j.state] + (isActive(j) && j.first ? ", läuft dann als Nächstes" : "")),
          isAdmin && j.id && j.kind === "music" && (isActive(j) ? !j.first : j.track_id) &&
            h("button", { onclick: () => playJob(j) }, "Als Nächstes")))),
      all.some((j) => !isActive(j)) ? h("button", { onclick: clearJobs }, "Erledigte ausblenden") : "",
    );
  }
}

const playJob = (j) =>
  run(() => api("POST", `/api/jobs/${j.id}/first`), accepted(j.label, true, isActive(j))).then(() => Promise.all([refreshJobs(), refreshLive()]));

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

$("#designs").append(...Object.entries(DESIGNS).map(([id, name]) =>
  h("div", {},
    h("label", {},
      h("input", { type: "radio", name: "design", value: id, className: "sr" }),
      h("img", { src: `/static/designs/${id}/preview.png`, alt: "", width: 480, height: 304, loading: "lazy" }),
      h("span", {}, name)),
    h("a", { href: `/?design=${id}`, target: "_blank", "aria-label": `Vorschau von ${name}` }, "Vorschau"))));

$("#designs").addEventListener("change", async ({ target }) => {
  const saved = await run(() => api("PUT", "/api/settings", { design: target.value }), `„${DESIGNS[target.value]}“ ist jetzt das Standard-Design`);
  if (saved) cfg = saved;
  for (const input of $("#designs").querySelectorAll("input")) input.checked = input.value === cfg.design;
});

function showSettings() {
  $("#music-limits").textContent = `Höchstens ${length(cfg.max_music_seconds)} und ${cfg.max_upload_mb} MB pro Titel`;
  if (!isAdmin) return;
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
    else if (input.type === "checkbox") input.checked = cfg[input.name];
    else input.value = input.dataset.factor ? cfg[input.name] / input.dataset.factor : cfg[input.name];
  }
}

$("#settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  const values = {};
  for (const input of event.target.querySelectorAll("input:not([type=radio])")) {
    values[input.name] = input.type === "number" ? input.valueAsNumber * (input.dataset.factor ?? 1)
      : input.type === "checkbox" ? input.checked : input.value;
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
