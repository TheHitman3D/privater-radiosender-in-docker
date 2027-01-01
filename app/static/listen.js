import { $, api, clock, DESIGNS, h, KIND } from "./common.js";

const audio = $("#audio");
const play = $("#play");
// off:     ausgeschaltet, keine Verbindung
// on:      läuft; bricht die Verbindung ab, wird sie automatisch neu aufgebaut
// standby: von außen angehalten (Auto, Sperrbildschirm, Anruf). Die Tonquelle bleibt gesetzt, denn nur
//          so zeigen Handy und Android Auto den Sender weiter an und können ihn fortsetzen.
let power = "off";
let retry = 0;
let retryTimer;
let onAir = null;

// --- Wiedergabe ------------------------------------------------------------------------------

function connect() {
  clearTimeout(retryTimer);
  play.classList.add("tuning");
  // Die Zeit in der Adresse verhindert, dass der Browser alten Ton aus dem Zwischenspeicher spielt.
  audio.src = `/stream.mp3?t=${Date.now()}`;
  audio.play().catch((error) => {
    if (error.name === "NotAllowedError") turnOff();
  });
  retryTimer = setTimeout(reconnect, 15000);
}

function reconnect() {
  if (power !== "on") return;
  retry += 1;
  $("#hint").textContent = "Verbindung unterbrochen, wird neu aufgebaut …";
  clearTimeout(retryTimer);
  retryTimer = setTimeout(connect, Math.min(15000, 1000 * 2 ** Math.min(retry, 4)));
}

function turnOn() {
  power = "on";
  retry = 0;
  $("#hint").textContent = "Wird eingeschaltet …";
  showPower();
  startMeter();
  connect();
}

function standby() {
  power = "standby";
  clearTimeout(retryTimer);
  $("#hint").textContent = "Angehalten";
  showPower();
}

function turnOff() {
  power = "off";
  clearTimeout(retryTimer);
  audio.pause();
  audio.removeAttribute("src"); // trennt die Verbindung; beim nächsten Einschalten geht es live weiter
  audio.load();
  $("#hint").textContent = "";
  showPower();
}

function showPower() {
  const on = power === "on";
  play.classList.toggle("on", on);
  if (!on) play.classList.remove("tuning");
  play.setAttribute("aria-pressed", on);
  play.setAttribute("aria-label", on ? "Radio ausschalten" : "Radio einschalten");
  $("#play-icon").setAttribute("d", on ? "M7 7h10v10H7z" : "M8 5v14l11-7z");
}

play.addEventListener("click", () => (power === "on" ? turnOff() : turnOn()));

audio.addEventListener("playing", () => {
  clearTimeout(retryTimer);
  retry = 0;
  play.classList.remove("tuning");
  $("#hint").textContent = "";
});
audio.addEventListener("waiting", () => {
  if (power !== "on") return;
  clearTimeout(retryTimer);
  retryTimer = setTimeout(reconnect, 4000);
});
for (const event of ["error", "ended"]) audio.addEventListener(event, reconnect);
audio.addEventListener("pause", () => {
  if (power === "on" && !audio.ended && !audio.error) standby();
});
// Setzt das System selbst fort, etwa nach einem Anruf, geht es live weiter statt mit altem Ton.
audio.addEventListener("play", () => {
  if (power === "standby") turnOn();
});

const volume = $("#volume");
audio.volume = 0.5;
if (audio.volume !== 0.5) {
  $("#volume-row").hidden = true; // iOS: Lautstärke geht nur über die Gerätetasten
} else {
  volume.value = localStorage.getItem("volume") ?? 0.9;
  const apply = () => (audio.volume = volume.value);
  volume.addEventListener("input", () => {
    apply();
    localStorage.setItem("volume", volume.value);
  });
  apply();
}

// --- Pegel -----------------------------------------------------------------------------------

// Der Pegel wird an einer Kopie des Signals gemessen. Wo der Browser das nicht kann (Safari),
// steht die Anzeige ruhig. Auf Handys und Tablets entfällt die Messung: Dort läuft das Radio meist im
// Hintergrund, und die Wiedergabe soll sich für das System wie bei jedem anderen Sender verhalten.
let meter;
function startMeter() {
  const capture = audio.captureStream ?? audio.mozCaptureStream;
  if (meter || !capture || matchMedia("(prefers-reduced-motion: reduce), (pointer: coarse)").matches) return;
  meter = new AudioContext();
  const analyser = meter.createAnalyser();
  analyser.fftSize = 1024;
  const samples = new Float32Array(analyser.fftSize);
  let source;
  audio.addEventListener("playing", () => {
    source?.disconnect();
    const stream = capture.call(audio);
    if (!stream.getAudioTracks().length) return;
    source = meter.createMediaStreamSource(stream);
    source.connect(analyser);
  });
  let level = 0;
  const draw = () => {
    requestAnimationFrame(draw);
    if (power !== "on") {
      play.style.removeProperty("--level");
      return;
    }
    analyser.getFloatTimeDomainData(samples);
    const rms = Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / samples.length);
    level = Math.max(Math.min(1, (rms / (audio.volume || 1)) * 3.2), level * 0.92);
    play.style.setProperty("--level", level.toFixed(3));
  };
  draw();
}

// --- Anzeige ---------------------------------------------------------------------------------

function drawScale(length) {
  const scale = $("#scale");
  const step = length > 1200 ? 60 : length > 90 ? 10 : 5;
  const major = length > 1200 ? 300 : length > 90 ? 60 : 15;
  const pixels = $("#dial").clientWidth / length; // je Sekunde; hält Abstand zur Endzeit am rechten Rand
  scale.setAttribute("viewBox", `0 0 ${length} 24`);
  scale.replaceChildren();
  const marks = [];
  for (let t = 0; t <= length; t += step) {
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    const big = t % major === 0;
    for (const [k, v] of Object.entries({ x1: t, x2: t, y1: 0, y2: big ? 24 : 12 })) line.setAttribute(k, v);
    if (big) line.setAttribute("class", "minute");
    scale.append(line);
    if (big && (t === 0 || (length - t) * pixels > 75)) marks.push([t, clock(t)]);
  }
  marks.push([length, clock(length)]);
  $("#marks").replaceChildren(
    ...marks.map(([t, text]) => h("li", { style: `left:${(t / length) * 100}%` }, text)),
  );
}

function moveNeedle(animate = true) {
  if (!onAir) return;
  const position = Math.min(onAir.length, (Date.now() - onAir.startedAt) / 1000);
  const needle = $("#needle");
  needle.style.transition = animate ? "" : "none";
  needle.style.transform = `translateX(${(position / onAir.length) * 100}%)`;
  document.body.style.setProperty("--progress", (position / onAir.length).toFixed(4));
}

/** Uhrzeit für Designs mit Zeigern, in Sekunden seit Mitternacht. */
function tellTime() {
  const now = new Date();
  document.body.style.setProperty("--now", now.getHours() * 3600 + now.getMinutes() * 60 + now.getSeconds());
}

let shown = "";
async function refresh() {
  const now = await api("GET", "/api/now").catch(() => null);
  if (!now) return;
  $("#station").textContent = now.name;
  $("#tagline").textContent = now.tagline;
  wear(now.design);
  const { track, overlay } = now;

  onAir = track && { length: track.length, startedAt: Date.now() - now.position * 1000 };
  const key = JSON.stringify([track, overlay, now.recent[0]?.started_at]);
  if (key !== shown) {
    shown = key;
    const spot = overlay ?? (track?.kind === "music" ? null : track);
    // Ein neues Element statt nur neuem Text: So können Designs den Wechsel animieren.
    const title = spot ? KIND[spot.kind] : (track?.title ?? "Sendepause");
    $("#title").replaceChildren(h("span", {}, title));
    $("#title").classList.toggle("long", title.length > 26);
    $("#artist").textContent = spot ? spot.title : (track?.artist ?? "Es ist noch keine Musik im Programm.");
    $("#dial").classList.toggle("idle", !track);
    document.title = track && !spot ? `${track.title} – ${now.name}` : now.name;
    if (track) drawScale(track.length);
    moveNeedle(false);
    $("#recent").replaceChildren(...now.recent.slice(track?.kind === "music" ? 1 : 0).map(recentRow));
    if (!$("#recent").children.length) $("#recent").append(h("p", { className: "dim" }, "Hier stehen gleich die letzten Titel."));
    if ("mediaSession" in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: $("#title").textContent,
        artist: $("#artist").textContent,
        album: now.name,
        artwork: [{ src: $("link[rel=apple-touch-icon]").href, sizes: "512x512", type: "image/png" }],
      });
    }
  }
}

// --- Design ----------------------------------------------------------------------------------

const preview = new URLSearchParams(location.search).get("design");
const paintFrame = () => ($("meta[name=theme-color]").content = getComputedStyle(document.body).backgroundColor);
let dressing = false;

/** Wechselt das Design, ohne die Seite neu zu laden: Die Musik läuft dabei weiter. */
function wear(design) {
  const old = $('link[rel=stylesheet][href*="/designs/"]');
  if (preview || dressing || old.href.includes(`/designs/${design}/`)) return;
  dressing = true;
  const sheet = old.cloneNode();
  const icon = $("link[rel=apple-touch-icon]");
  sheet.href = `/static/designs/${design}/style.css`;
  sheet.onload = () => {
    old.remove();
    icon.href = `/static/designs/${design}/cover.png`;
    dressing = false;
    shown = ""; // Skala und Bild auf dem Sperrbildschirm neu setzen
    paintFrame();
    refresh();
  };
  sheet.onerror = () => {
    sheet.remove();
    dressing = false;
  };
  old.after(sheet);
}

$("#designs").append(...Object.entries(DESIGNS).map(([id, name]) =>
  h("label", {},
    h("input", { type: "radio", name: "design", value: id, className: "sr" }),
    h("img", { src: `/static/designs/${id}/preview.png`, alt: "", width: 480, height: 304 }),
    h("span", {}, name))));

function tickDesign() {
  const { href } = $('link[rel=stylesheet][href*="/designs/"]');
  for (const input of $("#designs").querySelectorAll("input")) input.checked = href.includes(`/designs/${input.value}/`);
}

$("#open-designs").hidden = Boolean(preview);
$("#open-designs").addEventListener("click", () => {
  $("#design-error").textContent = "";
  tickDesign();
  $("#wardrobe").showModal();
});
$("#designs").addEventListener("change", async ({ target }) => {
  $("#design-error").textContent = "";
  try {
    await api("PUT", "/api/me/design", { design: target.value });
    refresh();
  } catch (error) {
    $("#design-error").textContent = error.message;
    tickDesign();
  }
});

function recentRow({ title, artist, started_at }) {
  const time = new Date(started_at * 1000).toLocaleTimeString("de", { hour: "2-digit", minute: "2-digit" });
  return h("li", {}, h("time", {}, time), h("span", {}, title, artist && h("span", { className: "by" }, ` – ${artist}`)));
}

if ("mediaSession" in navigator) {
  navigator.mediaSession.setActionHandler("play", turnOn);
  navigator.mediaSession.setActionHandler("pause", () => audio.pause());
  navigator.mediaSession.setActionHandler("stop", turnOff);
}

// --- Liedwünsche -----------------------------------------------------------------------------

const WISH = { open: "wartet auf Zusage", loading: "angenommen", accepted: "angenommen", declined: "abgelehnt" };

async function loadWishes() {
  const wishes = await api("GET", "/api/wishes/mine").catch(() => null);
  if (!wishes) return;
  $("#my-wishes").replaceChildren(...wishes.map((w) =>
    h("li", {},
      h("span", {}, w.title, h("span", { className: "by" }, ` – ${w.artist}`)),
      h("span", { className: w.state === "open" ? "by" : w.state }, WISH[w.state]),
      w.state === "open" && h("button", {
        className: "text", "aria-label": `Wunsch „${w.title}“ zurückziehen`,
        onclick: () => api("DELETE", `/api/wishes/${w.id}`).catch(() => {}).then(loadWishes),
      }, "Zurückziehen"))));
}

$("#wish").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const button = form.querySelector("button");
  button.disabled = true;
  $("#wish-error").textContent = "";
  try {
    await api("POST", "/api/wishes", Object.fromEntries(new FormData(form)));
    form.reset();
    loadWishes();
  } catch (error) {
    $("#wish-error").textContent = error.message;
  }
  button.disabled = false;
});

// --- Start -----------------------------------------------------------------------------------

const me = await api("GET", "/api/me");
$("#who").textContent = `Angemeldet als ${me.name}`;
$("#to-admin").hidden = !me.manages;
$("#preview").hidden = !preview || me.role !== "admin";
$("#take-design").addEventListener("click", async () => {
  await api("PUT", "/api/settings", { design: preview });
  location.href = "/admin#/einstellungen";
});
// Ein per Link freigeschaltetes Gerät käme nach dem Abmelden ohne neuen Link nicht mehr herein.
$("#logout").hidden = me.via !== "session";
$("#other-devices").hidden = !me.stream_key;
$("#logout").addEventListener("click", async () => {
  await api("POST", "/api/logout");
  location.href = "/login";
});

$("#copy").addEventListener("click", async () => {
  const address = `${location.origin}/stream.mp3?key=${me.stream_key}`;
  const field = $("#address");
  field.value = address;
  field.hidden = false;
  try {
    await navigator.clipboard.writeText(address);
    $("#copy").textContent = "Kopiert";
    setTimeout(() => ($("#copy").textContent = "Stream-Adresse kopieren"), 2500);
  } catch {
    field.select(); // ohne HTTPS gibt es keinen Zugriff auf die Zwischenablage
  }
});

refresh();
loadWishes();
setInterval(refresh, 4000);
setInterval(loadWishes, 15000);
tellTime();
setInterval(() => {
  moveNeedle();
  tellTime();
}, 1000);
paintFrame();
