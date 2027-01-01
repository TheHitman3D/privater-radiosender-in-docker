import { $, api } from "./common.js";

// Der Schlüssel steht hinter dem #. So landet er weder in Server-Protokollen noch in Link-Vorschauen.
const token = location.hash.slice(1);

api("GET", "/api/station").then(({ name }) => {
  $("#station").textContent = name;
  document.title = `Einladung – ${name}`;
});

function fail(error) {
  $("#invite").hidden = true;
  $("#error").textContent = error.message;
}

api("POST", "/api/login/link/check", { token }).then(({ name, signed_in_as }) => {
  if (signed_in_as) {
    // Sonst wäre der Link verbraucht, ohne dass ein neues Gerät dazukommt.
    $("#error").textContent = `Dieses Gerät ist schon als „${signed_in_as}“ angemeldet. Der Link bleibt gültig.`;
    $("#to-radio").hidden = false;
    return;
  }
  $("#greeting").textContent = `Hallo ${name}, hiermit schaltest du das Radio auf diesem Gerät frei.`;
  $("#invite").hidden = false;
  if (/Android/.test(navigator.userAgent)) {
    $("#in-app").href = `privatradio://einladung?adresse=${encodeURIComponent(location.origin)}&token=${token}`;
    $("#in-app").hidden = false;
  }
}).catch(fail);

$("#redeem").addEventListener("click", async (event) => {
  event.target.disabled = true;
  try {
    await api("POST", "/api/login/link", { token });
    location.replace("/");
  } catch (error) {
    event.target.disabled = false;
    fail(error);
  }
});
