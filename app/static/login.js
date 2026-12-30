import { $, api } from "./common.js";

api("GET", "/api/station").then(({ name }) => {
  $("#station").textContent = name;
  document.title = `Anmelden – ${name}`;
});

$("#form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.target.querySelector("button");
  button.disabled = true;
  $("#error").textContent = "";
  try {
    const { role } = await api("POST", "/api/login", Object.fromEntries(new FormData(event.target)));
    const wantsAdmin = new URLSearchParams(location.search).get("weiter") === "admin";
    location.href = wantsAdmin && role !== "listener" ? "/admin" : "/";
  } catch (error) {
    $("#error").textContent = error.message;
    button.disabled = false;
  }
});
