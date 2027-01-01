/** Baut ein DOM-Element. Texte landen immer als Textknoten, nie als HTML. */
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key in el && key !== "list" && key !== "form") el[key] = value;
    else el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

export const $ = (selector) => document.querySelector(selector);

export async function api(method, path, body) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("Der Server ist gerade nicht erreichbar.");
  }
  if (response.status === 401 && !path.startsWith("/api/login")) {
    location.href = "/login";
    return new Promise(() => {});
  }
  if (!response.ok) throw Object.assign(new Error(errorText(await response.text())), { status: response.status });
  return response.status === 204 ? null : response.json();
}

export function errorText(text) {
  try {
    const { detail } = JSON.parse(text);
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return "Bitte die Eingaben prüfen: " + detail.map((d) => d.msg).join(", ");
  } catch {
    /* reine Textantwort */
  }
  return text.length > 0 && text.length < 400 ? text : "Unerwarteter Fehler.";
}

export function clock(seconds) {
  const s = Math.max(0, Math.round(seconds));
  const pad = (n) => String(n).padStart(2, "0");
  const hours = Math.floor(s / 3600);
  const minutes = Math.floor((s % 3600) / 60);
  return hours ? `${hours}:${pad(minutes)}:${pad(s % 60)}` : `${minutes}:${pad(s % 60)}`;
}

/** Ordner unter static/designs */
export const DESIGNS = {
  auge: "Magisches Auge", kofferradio: "Kofferradio", kassette: "Kassette",
  plattencover: "Plattencover", anzeigetafel: "Anzeigetafel",
};

export const KIND = { music: "Musik", ad: "Werbung", jingle: "Ansage" };
