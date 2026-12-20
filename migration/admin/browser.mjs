import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const [origin, executable, profile] = process.argv.slice(2);
const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const credentials = JSON.parse(Buffer.concat(chunks).toString("utf8"));
const browser = spawn(executable, [
  "--headless=new",
  "--remote-debugging-port=0",
  "--user-data-dir=" + profile,
  "--no-first-run",
  "--disable-sync",
  "--disable-background-networking",
  "--no-proxy-server",
  "--host-resolver-rules=EXCLUDE 127.0.0.1, EXCLUDE localhost, MAP * ~NOTFOUND",
  "--window-size=1440,1000",
  "--lang=en-US",
  "about:blank",
], { stdio: "ignore", windowsHide: true });

async function until(label, probe, timeout = 40_000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const result = await probe();
    if (result) return result;
    await sleep(120);
  }
  throw new Error("Timed out checking " + label);
}

let socket;
const pending = new Map();
const responses = new Map();
const urls = new Map();
const failed = [];
let exceptions = 0;
let currentId = 0;
let authStatusRequest;

function command(method, params = {}) {
  const id = ++currentId;
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => {
      pending.delete(id);
      reject(new Error("Browser did not answer " + method));
    }, 15_000);
    pending.set(id, { resolve, reject, timeout, method });
    socket.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const response = await command("Runtime.evaluate", { expression, returnByValue: true });
  if (response.exceptionDetails) throw new Error("Dashboard script could not be evaluated");
  return response.result.value;
}

async function responded(path, status = 200) {
  try {
    await until(path, () => responses.get("/api/v1" + path) === status);
  } catch (error) {
    const observed = responses.get("/api/v1" + path);
    throw new Error(error.message + ", observed " + (observed ?? "no response"));
  }
}

async function page(path, request, visible) {
  responses.clear();
  const navigation = await command("Page.navigate", { url: origin + path });
  assert.equal(navigation.errorText, undefined, "Cannot load " + path);
  await responded(request);
  await until(path, () => evaluate(visible));
  console.log("Dashboard page verified " + path);
}

function includes(pattern) {
  return "Boolean(document.body?.innerText.match(" + pattern + "))";
}

function buttonMatching(pattern) {
  return 'Array.from(document.querySelectorAll("button")).find(button => ' + pattern + '.test(button.textContent.trim()))';
}

async function check(label, run) {
  try {
    await run();
  } catch (error) {
    failed.push(label);
    console.error(label + ": " + error.message);
  }
}

async function dragGateway() {
  const { x, y, nextY } = await evaluate(`(() => {
    const [first, second] = document.querySelectorAll("[data-gateway-row]");
    const handle = first.querySelector("button.cursor-grab");
    handle.scrollIntoView({ block: "center", behavior: "instant" });
    const start = handle.getBoundingClientRect();
    const destination = second.getBoundingClientRect();
    return { x: start.x + start.width / 2, y: start.y + start.height / 2,
      nextY: destination.y + destination.height / 2 };
  })()`);
  await command("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
  await command("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", buttons: 1, clickCount: 1 });
  for (const step of [y + 8, (y + nextY) / 2, nextY]) {
    await command("Input.dispatchMouseEvent", { type: "mouseMoved", x, y: step, button: "left", buttons: 1 });
    await sleep(120);
  }
  await command("Input.dispatchMouseEvent", { type: "mouseReleased", x, y: nextY, button: "left", clickCount: 1 });
}

try {
  const port = await until("browser startup", async () => {
    try {
      return (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0];
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
      return null;
    }
  });
  const pages = await (await fetch("http://127.0.0.1:" + port + "/json/list")).json();
  socket = new WebSocket(pages.find((entry) => entry.type === "page").webSocketDebuggerUrl);
  await once(socket, "open");
  socket.addEventListener("message", ({ data }) => {
    const message = JSON.parse(data);
    if (message.id !== undefined) {
      const request = pending.get(message.id);
      if (!request) return;
      pending.delete(message.id);
      clearTimeout(request.timeout);
      if (message.error) request.reject(new Error("Browser rejected " + request.method));
      else request.resolve(message.result);
    } else if (message.method === "Network.responseReceived") {
      const response = message.params.response;
      const url = new URL(response.url);
      if (url.origin === origin) {
        responses.set(url.pathname, response.status);
        urls.set(url.pathname, url);
      }
    } else if (message.method === "Fetch.requestPaused") {
      authStatusRequest = message.params.requestId;
    } else if (message.method === "Runtime.exceptionThrown") {
      exceptions++;
    }
  });
  await command("Page.enable");
  await command("Runtime.enable");
  await command("Network.enable");
  await command("Network.setCacheDisabled", { cacheDisabled: true });
  await command("Emulation.setTimezoneOverride", { timezoneId: "America/New_York" });
  await command("Fetch.enable", { patterns: [{ urlPattern: origin + "/api/v1/auth/status" }] });
  const landing = await command("Page.navigate", { url: origin });
  assert.equal(landing.errorText, undefined, "Cannot load local dashboard");
  await until("dashboard HTML", () => responses.get("/") === 200);
  await until("sign-in status request", () => authStatusRequest);
  await until("sign-in loading screen", () => evaluate('!!document.querySelector("[data-spinner] svg:not(.invisible)")'));
  await command("Fetch.fulfillRequest", {
    requestId: authStatusRequest,
    responseCode: 500,
    responseHeaders: [{ name: "Content-Type", value: "application/json" }],
    body: Buffer.from('{"detail":"Rehearsal unavailable"}').toString("base64"),
  });
  await until("sign-in error screen", () => evaluate(includes(/Server error|Ошибка сервера/i)));
  await command("Fetch.disable");
  await command("Page.reload");
  const login = 'input[autocomplete="username"]';
  const password = 'input[autocomplete="current-password"]';
  await responded("/auth/status");
  await until("owner sign-in form", () => evaluate("!!document.querySelector(" + JSON.stringify(password) + ")"));
  for (const [selector, value] of [[login, credentials.login], [password, credentials.password]]) {
    await evaluate("document.querySelector(" + JSON.stringify(selector) + ").focus()");
    await command("Input.insertText", { text: value });
  }
  await evaluate('document.querySelector("form button[type=submit]").click()');
  await responded("/auth/login");
  await until("signed-in dashboard", () => evaluate('location.pathname === "/dashboard"'));
  await page("/dashboard/transactions", "/transactions", includes(/Valutix/i));
  await evaluate('Array.from(document.querySelectorAll("button")).find(b => /Valutix/i.test(b.innerText)).click()');
  await until("Valutix date form", () => evaluate('document.querySelectorAll(\'input[type="date"]\').length === 2'));
  await evaluate('(() => {' +
    'const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;' +
    'for (const input of document.querySelectorAll(\'input[type="date"]\')) {' +
    'setter.call(input, "2026-12-15");' +
    'input.dispatchEvent(new Event("input", { bubbles: true }));' +
    'input.dispatchEvent(new Event("change", { bubbles: true }));' +
    '}})()');
  const loadReport = 'Array.from(document.querySelectorAll("button")).find(b => /Load report|Получить отчёт/.test(b.innerText))';
  await until("Valutix report submit", () => evaluate("!(" + loadReport + ").disabled"));
  await evaluate("(" + loadReport + ").click()");
  const reportPath = "/transactions/valutix-report/days";
  await responded(reportPath, 503);
  const report = urls.get("/api/v1" + reportPath);
  assert.equal(report.searchParams.get("from_day"), "2026-12-15");
  assert.equal(report.searchParams.get("through_day"), "2026-12-15");
  console.log("Dashboard Valutix report sent calendar dates in another browser timezone");
  await page("/dashboard/subscriptions", "/subscriptions", includes(/From panel|Из панели/));
  await responded("/subscriptions/panel-sync");
  await evaluate('Array.from(document.querySelectorAll("button")).find(b => /^(From panel|Из панели)$/.test(b.innerText.trim())).click()');
  await until("panel sync confirmation", () => evaluate(includes(/Update subscriptions from the panel|Обновить подписки из панели/)));
  await check("User activity column", () => page("/dashboard/users", "/users", `Boolean(${buttonMatching(/^(Activity|Активность)$/i)})`));
  await check("Revenue", () => page("/dashboard/analytics/revenue", "/analytics/revenue", includes(/Revenue|Выручка/i)));
  await check("Gateway reordering", async () => {
    const gatewayRows = 'document.querySelectorAll("[data-gateway-row]").length > 2';
    await page("/dashboard/settings/gateways", "/gateways", gatewayRows);
    const order = '[...document.querySelectorAll("[data-gateway-row]")].slice(0, 2).map(row => row.innerText)';
    const before = await evaluate(order);
    await dragGateway();
    await responded("/gateways/actions/reorder");
    await page("/dashboard/settings/gateways", "/gateways", gatewayRows);
    assert.deepEqual(await evaluate(order), [before[1], before[0]]);
    console.log("Dashboard gateway order persisted after reload");
  });

  await check("Appearance reset warning", async () => {
    await page("/dashboard/settings/appearance", "/appearance/dashboard", includes(/Snowfall|Снегопад/i));
    await evaluate(`${buttonMatching(/^(Reset|Сбросить)$/i)}.click()`);
    await until("PWA reset warning", () => evaluate(includes(/PWA icon will be deleted|иконка PWA будут удалены/i)));
    await evaluate('localStorage.setItem("remnashop_language", "ru")');
    await page("/dashboard/settings/appearance", "/appearance/dashboard", includes(/Снегопад/i));
    await evaluate(`${buttonMatching(/^(Сброс|Сбросить)$/i)}.click()`);
    await until("Russian PWA reset warning", () => evaluate(includes(/иконка PWA будут удалены/i)));
  });
  await check("Translations", () => page("/dashboard/settings/translations", "/settings/locales", includes(/Locale editor|Редактор локалей/i)));
  await check("Backup settings", () => page("/dashboard/settings/backups", "/backups/settings", includes(/Backup|Резервн/i)));
  await command("Page.navigate", { url: origin + "/pilot-check-route-missing" });
  await until("404 page", () => evaluate(includes(/404|Page not found|Страница не найдена/)));
  assert.deepEqual(failed, [], "Dashboard checks failed");
  assert.equal(exceptions, 0, "Unexpected dashboard exceptions");
  console.log("Dashboard browser checks passed");
} finally {
  socket?.close();
  if (browser.exitCode === null) {
    browser.kill();
    await once(browser, "exit");
  }
}
