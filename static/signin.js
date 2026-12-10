"use strict";

const $ = (id) => document.getElementById(id);
const loginForm = $("login-form");
const registerForm = $("register-form");
const statusLine = $("signin-status");

function setStatus(text, kind = "") {
  statusLine.textContent = text;
  statusLine.className = "status " + kind;
}

function showForm(register) {
  loginForm.hidden = register;
  registerForm.hidden = !register;
  $("show-login").setAttribute("aria-pressed", String(!register));
  $("show-register").setAttribute("aria-pressed", String(register));
  $("form-title").textContent = register ? "Request access" : "Sign in";
  $("form-lead").textContent = register
    ? "Choose a username and the role you need. An administrator reviews every request."
    : "Use the account issued by your workspace administrator.";
  setStatus("");
}

async function post(path, payload) {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-WSI-Request": "1" },
    body: JSON.stringify(payload),
  });
  let data = {};
  try { data = await response.json(); } catch { /* empty body */ }
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

$("show-login").addEventListener("click", () => showForm(false));
$("show-register").addEventListener("click", () => showForm(true));

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(loginForm);
  const button = loginForm.querySelector("button");
  button.disabled = true;
  setStatus("Signing in…");
  try {
    await post("/api/login", { username: form.get("username").trim().toLowerCase(), password: form.get("password") });
    location.href = "/workspace";
  } catch (error) {
    setStatus(error.message, "error");
    button.disabled = false;
  }
});

registerForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(registerForm);
  try {
    const data = await post("/api/register", {
      username: form.get("username").trim().toLowerCase(),
      password: form.get("password"),
      role: form.get("role"),
    });
    registerForm.reset();
    showForm(false);
    setStatus(data.message, "ok");
  } catch (error) {
    setStatus(error.message, "error");
  }
});

// Already signed in? Go straight to the workspace.
fetch("/api/me", { credentials: "same-origin" }).then((r) => { if (r.ok) location.href = "/workspace"; }).catch(() => {});

fetch("/api/config").then((r) => r.json()).then((config) => {
  if (!config.demo) return;
  const rows = $("demo-rows");
  for (const user of config.demo_users) {
    const tr = document.createElement("tr");
    const name = document.createElement("td");
    name.innerHTML = `<code></code>`;
    name.firstChild.textContent = user;
    const action = document.createElement("td");
    action.className = "r";
    const use = document.createElement("button");
    use.type = "button";
    use.className = "sm";
    use.textContent = "Use";
    use.addEventListener("click", () => {
      showForm(false);
      loginForm.username.value = user;
      loginForm.password.value = config.demo_password;
      loginForm.querySelector("button").focus();
    });
    action.append(use);
    tr.append(name, action);
    rows.append(tr);
  }
  const pw = document.createElement("tr");
  pw.innerHTML = `<td colspan="2" class="small muted">Password: <code></code></td>`;
  pw.querySelector("code").textContent = config.demo_password;
  rows.append(pw);
  $("demo-box").hidden = false;
}).catch(() => {});
