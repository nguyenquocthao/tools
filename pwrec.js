#!/usr/bin/env node
// Playwright in the signed-in profile ~/.playwright-profile: look at a page, record steps to an MP4
// with the page URL (top bar) and step captions (bottom bar) burned in, or call the API as the
// profile's user.
//
// The shared window: `open` starts a normal Chromium window on the profile that pwrec can attach
// to (CDP on 127.0.0.1:PWREC_PORT). inspect/run/api work in that window's current tab while it is
// open (start it if it isn't), so you and pwrec take turns in the same tab: sign in there, let pwrec
// act, carry on. Don't type while pwrec acts. Closing the window ends it; the profile keeps the
// session. A window from `playwright open` locks the profile without the port: close it, use `open`.
// A recording (`run` without --no-record) needs its own headless browser: it runs headless when no
// window is open, and attached without video when one is. --headless forces that private headless
// browser (fails while the window is open).
//
//   node pwrec.js open [url]
//       start the window (or open url in a new tab of the running one).
//   node pwrec.js close
//       close whatever holds the profile (the window, or a `playwright open` one) so a recording can
//       run headless. Note inspect/run/api restart the window if none is open: close right before `run`.
//   node pwrec.js inspect <url|-> [--do CODE | --steps FILE] [--full] [--shot PNG] [--new-tab] [--headless]
//       final URL, title, signed-in, page errors, the page's interactive elements (aria snapshot;
//       --full for all) and a screenshot. --do/--steps run first, so it's also the "try one step" loop.
//       <url> loads that page first, which resets it (an open dialog or wizard closes). `-` stays on
//       the current tab as it is, so a multi-step dialog goes one step per call:
//       `inspect https://example.org --new-tab`, then `inspect - --do …`.
//       (`run` without --url also starts from the page as it is.)
//   node pwrec.js run <FILE | --do CODE> [--url URL] [--out DIR] [--name NAME] [--no-record] [--no-cursor] [--new-tab] [--headless]
//       FILE: module.exports = async (h) => { ... } with the helpers below. Writes DIR/NAME.mp4,
//       DIR/NAME-sheet.png (one frame per caption + the last frame: check the video from this, not
//       frame by frame) and DIR/NAME.json (urls, captions, errors, log). DIR defaults to pwrecordings/
//       (scratchpads get wiped); a rerun with the same NAME overwrites. The video shows a mouse
//       pointer that glides to each target (--no-cursor: none).
//       --fake-mic WAV (with --headless): the microphone is granted and plays WAV (16-bit PCM; it
//       loops, so pad the end with silence).
//   node pwrec.js api <METHOD> <path> [json] [--headless]     e.g. api GET /status
//       (attached, it reads the token in a background tab and closes it). Exit 1 on HTTP >= 400.
//   node pwrec.js sheet <video> [--at 3,10,20] [--n 6] [--out PNG]
// --timeout MS (Playwright's default 30000 per action). Use Playwright with Chromium installed;
// MP4 recording and contact sheets also need ffmpeg, ffprobe, and DejaVu fonts.
//
// Helpers (h.*, also in scope for --do with require): page, ctx, go(url), caption(text|null),
// step(text, fn), click(target), type(target, text), select(target, label), upload(target, files),
// moveTo(target), find(target), within(locator | "dialog") → the same click/type/select/upload/
// find/moveTo scoped to it, until(fn, {timeout, every}) → fn()'s first truthy value, shot(name),
// wait(ms), log(...), api(method, path, body) (uses the browser profile), errors (console/page/HTTP errors
// so far). A target is a Locator or a string: the button/link/tab/… with that exact name, else a
// field with that label, else that exact text.
//
// No audio. Never screenshot with `clip`: it puts blink frames into the video;
// shot() takes the full viewport only.
// Use full URLs for browsing, or set PWREC_APP to resolve relative URLs. Set PWREC_API for API calls.
// Optional PWREC_TOKEN_KEY reads a bearer token from the configured app's localStorage; sign in first.
// The persistent profile (~/.playwright-profile by default) retains browser sign-ins; do not share it.
// Override with PWREC_PROFILE to use a separate profile. PWREC_PORT defaults to 9339.
// JSON on stdout, progress on stderr: don't 2>&1 into jq.

const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFileSync, spawn } = require("child_process");

const { chromium } = (() => {
  try { return require("playwright"); } catch {
    return require(path.join(execFileSync("npm", ["root", "-g"]).toString().trim(), "playwright"));
  }
})();

const PROFILE = process.env.PWREC_PROFILE || path.join(os.homedir(), ".playwright-profile");
const APP = process.env.PWREC_APP || undefined;
const API = process.env.PWREC_API || undefined;
const TOKEN_KEY = process.env.PWREC_TOKEN_KEY || undefined;
const PORT = +(process.env.PWREC_PORT || 9339);
const CDP = `http://127.0.0.1:${PORT}`;
const W = 1440, H = 900, TOP = 40, BOTTOM = 64;
// Keep Chromium's back-forward cache so Back behaves like it does in a regular browser.
const IGNORE_ARGS = ["--disable-back-forward-cache"];
const FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf";
const CAPTION_FONT = fs.existsSync("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")
  ? "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" : "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf";
const INTERACTIVE = /^\s*- (button|link|textbox|combobox|listbox|option|checkbox|radio|radiogroup|switch|tab|menuitem|slider|spinbutton|searchbox|heading|dialog|alertdialog|alert|status)\b/;

const err = (...a) => console.error(...a);
const die = (msg) => { err(msg); process.exit(1); };

function parseArgs(argv) {
  const pos = [], opt = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (!a.startsWith("--")) pos.push(a);
    else if (["--full", "--no-record", "--no-cursor", "--headless", "--new-tab"].includes(a)) opt[a.slice(2)] = true;
    else opt[a.slice(2)] = argv[++i];
  }
  return { pos, opt };
}

function webUrl(value, base, label) {
  let url;
  try { url = new URL(value, base); }
  catch { throw new Error(`${label}: expected a valid URL`); }
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password)
    throw new Error(`${label}: use an HTTP(S) URL without embedded credentials`);
  return url;
}

function appUrl(value) {
  const base = APP ? webUrl(APP, undefined, "PWREC_APP") : undefined;
  return webUrl(value, base, "Page URL (use a full URL or set PWREC_APP)").href;
}

function apiUrl(p) {
  if (!API) throw new Error("Set PWREC_API to use the API command or helper");
  if (TOKEN_KEY && !APP) throw new Error("Set PWREC_APP when using PWREC_TOKEN_KEY");
  if (TOKEN_KEY) webUrl(APP, undefined, "PWREC_APP");
  const base = webUrl(API, undefined, "PWREC_API");
  if (base.search || base.hash) throw new Error("PWREC_API must not include a query or fragment");
  if (!p.startsWith("/") || p.startsWith("//") || p.includes("\\"))
    throw new Error("API path must start with a single slash");
  return new URL(base.href.replace(/\/$/, "") + p).href;
}

async function pageToken(page) {
  if (!TOKEN_KEY || !APP) return null;
  const origin = webUrl(APP, undefined, "PWREC_APP").origin;
  if (new URL(page.url()).origin !== origin) return null;
  return page.evaluate(({ key, origin }) =>
    location.origin === origin ? localStorage.getItem(key) : null,
  { key: TOKEN_KEY, origin }).catch(() => null);
}

function requireChromium() {
  const executable = chromium.executablePath();
  try { fs.accessSync(executable, fs.constants.X_OK); }
  catch { die(`Playwright Chromium is missing or not executable at ${executable}. Run \`playwright install chromium\` with the matching Playwright version, then retry.`); }
}

async function launch({ record, dir, fakeMic }) {
  requireChromium();
  try {
    // Use the full Chromium binary in headless mode so it can reuse the desktop profile's cookies.
    return await chromium.launchPersistentContext(PROFILE, {
      channel: "chromium", headless: true, viewport: { width: W, height: H }, ignoreDefaultArgs: IGNORE_ARGS,
      ...(record ? { recordVideo: { dir, size: { width: W, height: H } } } : {}),
      ...(fakeMic ? {
        permissions: ["microphone"],
        args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
          `--use-file-for-fake-audio-capture=${path.resolve(fakeMic)}`, "--autoplay-policy=no-user-gesture-required"],
      } : {}),
    });
  } catch (e) {
    if (/ProcessSingleton|already in use|SingletonLock/i.test(e.message))
      die(`${PROFILE} is in use: \`node pwrec.js close\` (or wait for another pwrec run) first, or drop --headless to work in the window.`);
    throw e;
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const NOT_ATTACHABLE = (pid) => `${PROFILE} is open in a window pwrec can't attach to (pid ${pid}, e.g. \`playwright open\`): \`node pwrec.js close\`, then \`node pwrec.js open [url]\`.`;

// Who holds the profile: SingletonLock points at "<host>-<pid>" of the browser. Our window has
// the debugging port on its command line; `playwright open` and headless runs don't. null = free
// (no lock, or a stale one Chromium takes over itself).
function profileOwner() {
  let pid, cmd;
  try { pid = fs.readlinkSync(path.join(PROFILE, "SingletonLock")).split("-").pop(); } catch { return null; }
  // Chromium rewrites its title: cmdline is one space-joined string, not NUL-separated args.
  try { cmd = fs.readFileSync(`/proc/${pid}/cmdline`, "utf8").split(/[\0 ]/); } catch { return null; }
  if (!cmd.includes(`--user-data-dir=${PROFILE}`)) return null;
  return { pid, attachable: cmd.includes(`--remote-debugging-port=${PORT}`) };
}

// The window runs in a detached copy of this script (`__window`), so it outlives the pwrec call
// that started it; that process exits when the window is closed.
async function startWindow(url) {
  requireChromium();
  const args = [__filename, "__window", ...(url ? [appUrl(url)] : [])];
  const logFile = path.join(os.tmpdir(), "pwrec-window.log");
  const out = fs.openSync(logFile, "a");
  const child = spawn(process.execPath, args, { detached: true, stdio: ["ignore", out, out] });
  fs.closeSync(out);
  let startupError;
  child.once("error", (e) => { startupError = e.message; });
  child.once("exit", (code, signal) => { startupError = `window process exited (${signal ?? code})`; });
  child.unref();
  for (let i = 0; i < 60; i++) {
    await sleep(500);
    if (startupError) die(`${startupError}: see ${logFile}`);
    if (await fetch(CDP + "/json/version").then((r) => r.ok, () => false)) return;
  }
  die(`the window didn't come up in 30 s: see ${logFile}`);
}

async function keepWindow(url) {
  const ctx = await chromium.launchPersistentContext(PROFILE, {
    channel: "chromium", headless: false, viewport: null, ignoreDefaultArgs: IGNORE_ARGS,
    args: [`--remote-debugging-port=${PORT}`], handleSIGINT: false, handleSIGHUP: false,
  });
  ctx.on("close", () => process.exit(0));
  if (url) await (ctx.pages()[0] ?? (await ctx.newPage())).goto(appUrl(url)).catch((e) => err(e.message));
}

// A tab in the window (ctx.newPage() would open a separate window). background: you stay on your
// tab, and closing it later doesn't switch you to a neighbour.
async function openTab(browser, ctx, background = false) {
  const cdp = await browser.newBrowserCDPSession();
  const [page] = await Promise.all([ctx.waitForEvent("page"), cdp.send("Target.createTarget", { url: "about:blank", background })]);
  await cdp.detach();
  return page;
}

// The tab you're looking at: /json/list is ordered by when each tab was last active, so its
// first page. In-page signals don't work: Playwright emulates focus, so every page says it has
// focus and is visible.
async function currentTab(browser, ctx) {
  const pages = ctx.pages().filter((p) => !p.url().startsWith("devtools://"));
  if (!pages.length) return openTab(browser, ctx);
  const active = (await fetch(CDP + "/json/list").then((r) => r.json(), () => [])).find((t) => t.type === "page" && !t.url.startsWith("devtools://"));
  for (const p of pages) {
    const s = await ctx.newCDPSession(p);
    const { targetInfo } = await s.send("Target.getTargetInfo");
    await s.detach();
    if (targetInfo.targetId === active?.id) return p;
  }
  return pages.at(-1);
}

// Where a command works: the window (attached; started first if the profile is free), or a
// private headless browser for --headless and for recordings when no window is open.
// done() closes the headless browser, or just disconnects from the window (closeTab: and closes
// the tab this call opened).
async function session({ headless, record, dir, newTab, closeTab, fakeMic }) {
  const owner = profileOwner();
  if (fakeMic && !headless) die("--fake-mic needs --headless (the window uses the real microphone)");
  if (headless || (record && !owner)) {
    const ctx = await launch({ record, dir, fakeMic });
    return { ctx, page: ctx.pages()[0] ?? (await ctx.newPage()), attached: false, done: () => ctx.close() };
  }
  if (owner && !owner.attachable) die(NOT_ATTACHABLE(owner.pid));
  if (!owner) { err(`starting the window on ${PROFILE} (port ${PORT})`); await startWindow(); }
  if (record) err("working in the open window: no video (close the window to record one)");
  const browser = await chromium.connectOverCDP(CDP);
  const ctx = browser.contexts()[0];
  const page = newTab ? await openTab(browser, ctx, closeTab) : await currentTab(browser, ctx);
  return {
    ctx, page, attached: true,
    async done() { if (newTab && closeTab) await page.close().catch(() => {}); await browser.close(); },
  };
}

// Everything a steps file or --do uses. `t()` is seconds since the video started.
// The video's mouse pointer (headless video has none): an arrow that follows mousemove and a ring
// on mousedown, drawn in the page. An init script only runs on later documents, so run() also
// evaluates it in the current one.
const CURSOR = () => {
  const install = () => {
    if (document.getElementById("__pwrec_cursor")) return;
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), arrow = document.createElementNS(ns, "path");
    for (const [k, v] of Object.entries({ width: 28, height: 28, viewBox: "0 0 24 24" })) svg.setAttribute(k, v);
    for (const [k, v] of Object.entries({ d: "M3 2l7.5 19 2.6-7.9L21 10.5z", fill: "#111", stroke: "#fff", "stroke-width": 1.6, "stroke-linejoin": "round" })) arrow.setAttribute(k, v);
    svg.append(arrow);
    // A full-viewport, click-through layer. Native modal dialogs and popovers sit in the top layer,
    // above any z-index, so the layer is a popover too and re-enters the top layer above them.
    const layer = document.createElement("div"), c = document.createElement("div"), ring = document.createElement("div");
    layer.id = "__pwrec_cursor"; layer.setAttribute("popover", "manual");
    Object.assign(layer.style, { position: "fixed", inset: "0", width: "100vw", height: "100vh", margin: "0", padding: "0", border: "0",
      background: "transparent", overflow: "visible", zIndex: 2147483647, pointerEvents: "none" });
    c.append(svg);
    Object.assign(c.style, { position: "absolute", left: "720px", top: "450px", transform: "translate(-3px,-2px)" });
    Object.assign(ring.style, { position: "absolute", width: "34px", height: "34px", borderRadius: "50%", border: "3px solid #e8453c",
      opacity: "0", transform: "translate(-17px,-17px) scale(.4)" });
    layer.append(ring, c);
    document.documentElement.append(layer);
    const raise = () => {
      if (!layer.showPopover) return;
      const open = layer.matches(":popover-open");
      if (open && !document.querySelector("dialog:modal, :popover-open:not(#__pwrec_cursor)")) return;
      if (open) layer.hidePopover();
      layer.showPopover();
    };
    raise();
    window.__pwrecCursor = (x, y) => { raise(); c.style.left = x + "px"; c.style.top = y + "px"; };
    addEventListener("mousemove", (e) => window.__pwrecCursor(e.clientX, e.clientY), true);
    addEventListener("mousedown", (e) => {
      Object.assign(ring.style, { left: e.clientX + "px", top: e.clientY + "px", transition: "none", opacity: "1", transform: "translate(-17px,-17px) scale(.4)" });
      requestAnimationFrame(() => Object.assign(ring.style, { transition: "opacity .45s, transform .45s", opacity: "0", transform: "translate(-17px,-17px) scale(1.3)" }));
    }, true);
  };
  if (document.readyState === "loading") addEventListener("DOMContentLoaded", install); else install();
};

function helpers(ctx, page, t0, { cursor = false } = {}) {
  const t = () => +((Date.now() - t0) / 1000).toFixed(2);
  const rec = { urls: [], captions: [], errors: [], log: [] };
  // Console errors, uncaught exceptions, failed requests and HTTP >= 400, one row per distinct text
  // (n = how often), so steps files don't each attach their own listeners.
  const seen = new Map();
  const noteError = (text) => {
    text = text.replace(/\s+/g, " ").slice(0, 300);
    if (seen.has(text)) seen.get(text).n++;
    else if (seen.size < 100) { const row = { t: t(), n: 1, error: text }; seen.set(text, row); rec.errors.push(row); }
  };
  page.on("console", (m) => { if (m.type() === "error") noteError(`console: ${m.text()}`); });
  page.on("pageerror", (e) => noteError(`pageerror: ${e.message}`));
  page.on("requestfailed", (r) => { const f = r.failure()?.errorText; if (f !== "net::ERR_ABORTED") noteError(`failed ${r.method()} ${r.url()} ${f}`); });
  page.on("response", (r) => { if (r.status() >= 400) noteError(`HTTP ${r.status()} ${r.request().method()} ${r.url()}`); });
  let at = { x: W / 2, y: H / 2 }; // where the pointer is; a new document draws it there again
  if (cursor) page.on("load", () => page.evaluate((p) => window.__pwrecCursor?.(p.x, p.y), at).catch(() => {}));
  page.on("framenavigated", (f) => {
    if (f !== page.mainFrame()) return;
    let url = f.url();
    try { url = decodeURI(url); } catch {}
    if (rec.urls.at(-1)?.url !== url) rec.urls.push({ t: t(), url });
  });
  const log = (...a) => { const line = a.map((x) => (typeof x === "string" ? x : JSON.stringify(x))).join(" "); rec.log.push({ t: t(), line }); err(`${t().toFixed(1)}s`, line); };
  const wait = (ms) => page.waitForTimeout(ms);
  // First kind that is on the page now (a union's .first() is DOM order, so a matching paragraph
  // could win over the button); none yet → the union, so Playwright's auto-wait still applies.
  // root: the page, or a Locator (within()) to search inside.
  const find = async (target, root = page) => {
    if (typeof target !== "string") return target;
    const roles = ["button", "link", "tab", "menuitem", "radio", "checkbox", "switch", "option", "combobox", "textbox"];
    let byRole = root.getByRole(roles[0], { name: target, exact: true });
    for (const r of roles.slice(1)) byRole = byRole.or(root.getByRole(r, { name: target, exact: true }));
    const kinds = [byRole, root.getByLabel(target, { exact: true }), root.getByText(target, { exact: true })];
    for (const k of kinds) if (await k.count()) return k.first();
    return kinds[0].or(kinds[1]).or(kinds[2]).first();
  };
  // Glide the pointer to the element's centre (recordings only; Playwright's own clicks teleport).
  const glide = async (loc) => {
    if (!cursor) return;
    const b = await loc.boundingBox().catch(() => null);
    if (!b) return;
    const to = { x: b.x + b.width / 2, y: b.y + b.height / 2 };
    await page.mouse.move(to.x, to.y, { steps: Math.max(12, Math.round(Math.hypot(to.x - at.x, to.y - at.y) / 12)) });
    at = to;
  };
  // Scroll to the element, move the pointer there and outline it for a moment, so the video shows
  // what is about to be used.
  const mark = async (loc) => {
    await loc.scrollIntoViewIfNeeded().catch(() => {});
    await glide(loc);
    await loc.evaluate((el) => {
      const o = el.style.outline, oo = el.style.outlineOffset;
      el.style.outline = "3px solid #e8453c"; el.style.outlineOffset = "2px";
      setTimeout(() => { el.style.outline = o; el.style.outlineOffset = oo; }, 900);
    }).catch(() => {});
    await wait(600);
  };
  // The element actions, searching the page or inside root.
  const actions = (root) => ({
    find: (target) => find(target, root),
    async moveTo(target) { const loc = await find(target, root); await loc.scrollIntoViewIfNeeded().catch(() => {}); await glide(loc); return loc; },
    async click(target, opts) { const loc = await find(target, root); await mark(loc); await loc.click(opts); await wait(500); },
    async type(target, text, { delay = 50 } = {}) { const loc = await find(target, root); await mark(loc); await loc.fill(""); await loc.pressSequentially(text, { delay }); await wait(400); },
    async select(target, label) { const loc = await find(target, root); await mark(loc); await loc.selectOption(typeof label === "string" ? { label } : label); await wait(500); },
    // target: the file input itself, or the button that opens the file chooser. A button that opens
    // no chooser (the app clicks a hidden input itself) falls back to the first file input in root.
    async upload(target, files) {
      const loc = await find(target, root);
      if (await loc.evaluate((el) => el.tagName === "INPUT" && el.type === "file").catch(() => false)) { await loc.setInputFiles(files); await wait(500); return; }
      await mark(loc);
      const chooser = page.waitForEvent("filechooser", { timeout: 5000 }).catch(() => null);
      await loc.click();
      const fc = await chooser;
      if (fc) await fc.setFiles(files); else await root.locator('input[type="file"]').first().setInputFiles(files);
      await wait(500);
    },
  });
  const h = {
    ctx, page, t, wait, log, rec, ...actions(page),
    get errors() { return rec.errors; },
    within: (root) => actions(root === "dialog" ? page.getByRole("dialog").last() : root),
    // Poll fn until it returns something truthy (that value is returned); throws after timeout.
    async until(fn, { timeout = 60000, every = 2000, what = "until()" } = {}) {
      const end = Date.now() + timeout;
      for (;;) {
        const v = await fn();
        if (v) return v;
        if (Date.now() > end) throw new Error(`${what} not true after ${timeout} ms`);
        await wait(every);
      }
    },
    async go(url, { idle = 10000 } = {}) {
      const full = appUrl(url);
      await page.goto(full, { waitUntil: "load" });
      await page.waitForLoadState("networkidle", { timeout: idle }).catch(() => {});
    },
    caption(text) { rec.captions.push({ t: t(), text: text ?? "" }); if (text) log("caption:", text); },
    async step(text, fn) { h.caption(text); await wait(1200); if (fn) await fn(); await wait(1500); },
    async shot(name, dir = h.dir) { const p = path.resolve(dir, name.endsWith(".png") ? name : name + ".png"); await page.screenshot({ path: p }); return p; },
    async api(method, p, body) {
      const url = apiUrl(p);
      let token = null;
      if (TOKEN_KEY) {
        token = await pageToken(page);
        if (!token) { await h.go(APP); token = await pageToken(page); }
        if (!token) throw new Error("No token in the configured app's localStorage; sign in first with pwrec.js open");
      }
      const r = await ctx.request.fetch(url, {
        method, data: body === undefined ? undefined : body,
        ...(token ? { maxRedirects: 0 } : {}),
        headers: { ...(token ? { Authorization: "Bearer " + token } : {}), ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
      });
      const text = await r.text();
      let json; try { json = JSON.parse(text); } catch { json = text; }
      h.apiStatus = r.status();
      if (!r.ok()) log("api", method, p, r.status(), text.slice(0, 300));
      return json;
    },
  };
  return h;
}

function loadSteps(opt, file) {
  if (opt.do) {
    const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
    const names = ["h", "page", "ctx", "go", "caption", "step", "click", "type", "select", "upload", "moveTo", "within", "until", "shot", "wait", "log", "api", "find"];
    const fn = new AsyncFunction(...names, "require", opt.do);
    return (h) => fn(h, ...names.slice(1).map((n) => h[n]), require);
  }
  if (!file) return null;
  try { return require(path.resolve(file)); } catch (e) {
    if (e.code === "ERR_REQUIRE_ASYNC_MODULE") die(`${file} uses top-level await: put the code inside module.exports = async (h) => { ... }`);
    throw e;
  }
}

function ffEscape(p) { return p.replace(/\\/g, "\\\\").replace(/'/g, "\\'").replace(/:/g, "\\:"); }

// Raw webm → MP4 with the URL bar on top and the caption bar below the page.
function burn(webm, mp4, rec, duration, tmp) {
  const parts = [`[0:v]pad=${W}:${H + TOP + BOTTOM}:0:${TOP}:color=0xf1f3f4,drawbox=x=0:y=${TOP + H}:w=${W}:h=${BOTTOM}:color=0x111111:t=fill`];
  const segs = (list) => list.map((x, i) => ({ ...x, end: list[i + 1]?.t ?? duration + 1 })).filter((x) => x.text !== "" && x.url !== "");
  segs(rec.urls).forEach((u, i) => {
    const f = path.join(tmp, `url${i}.txt`); fs.writeFileSync(f, u.url);
    parts.push(`drawtext=fontfile=${FONT}:textfile='${ffEscape(f)}':expansion=none:fontsize=18:fontcolor=0x202124:x=16:y=(${TOP}-th)/2:enable='between(t,${u.t},${u.end})'`);
  });
  segs(rec.captions).forEach((c, i) => {
    const f = path.join(tmp, `cap${i}.txt`); fs.writeFileSync(f, c.text);
    parts.push(`drawtext=fontfile=${CAPTION_FONT}:textfile='${ffEscape(f)}':expansion=none:fontsize=${c.text.includes("\n") ? 19 : 22}:line_spacing=4:fontcolor=white:x=(w-tw)/2:y=${TOP + H}+(${BOTTOM}-th)/2:enable='between(t,${c.t},${c.end})'`);
  });
  const script = path.join(tmp, "filter.txt");
  fs.writeFileSync(script, parts.join(",") + "[v]");
  execFileSync("ffmpeg", ["-v", "error", "-y", "-i", webm, "-filter_complex_script", script, "-map", "[v]",
    "-c:v", "libx264", "-crf", "23", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", mp4], { stdio: ["ignore", "inherit", "inherit"] });
}

function probeDuration(file) {
  return +execFileSync("ffprobe", ["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", file]).toString().trim() || 0;
}

// One image of frames at `times` (default: evenly spaced), 3 per row, for checking a video at a glance.
function sheet(video, out, times, n = 6) {
  const d = probeDuration(video);
  if (!times?.length) times = Array.from({ length: n }, (_, i) => (d * (i + 0.5)) / n);
  times = times.map((x) => Math.min(Math.max(0, x), Math.max(0, d - 0.1)));
  if (times.length > 12) times = [...times.slice(0, 11), times.at(-1)]; // keep the last frame
  const args = ["-v", "error", "-y"];
  times.forEach((x) => args.push("-ss", x.toFixed(2), "-i", video));
  const cols = Math.min(3, times.length), rows = Math.ceil(times.length / cols);
  const lab = times.map((x, i) => `[${i}:v]scale=640:-2,drawtext=fontfile=${FONT}:text='${x.toFixed(1)}s':fontsize=20:fontcolor=white:box=1:boxcolor=0xe8453c:x=w-tw-6:y=h-th-6[f${i}]`);
  const inputs = times.map((_, i) => `[f${i}]`).join("");
  const layout = times.map((_, i) => `${(i % cols) ? Array.from({ length: i % cols }, () => "w0").join("+") : 0}_${Math.floor(i / cols) ? Array.from({ length: Math.floor(i / cols) }, () => "h0").join("+") : 0}`).join("|");
  const fc = times.length === 1 ? `${lab[0].replace(/\[f0\]$/, "")}` : `${lab.join(";")};${inputs}xstack=inputs=${times.length}:layout=${layout}:fill=white`;
  execFileSync("ffmpeg", [...args, "-filter_complex", fc, "-frames:v", "1", out], { stdio: ["ignore", "inherit", "inherit"] });
  return { sheet: out, at: times.map((x) => +x.toFixed(1)), rows };
}

async function cmdInspect(url, opt) {
  if (!url) die("usage: inspect <url|-> [--do CODE | --steps FILE] [--full] [--shot PNG] [--new-tab] [--headless]");
  // "-": stay on the page as it is (an open dialog, a half-filled form), so each call does only the
  // next step. Only the window's current tab has such a page; a new tab or headless browser is blank.
  const here = url === "-";
  if (here && (opt["new-tab"] || opt.headless)) die("inspect -: continues in the window's current tab, so it can't take --new-tab or --headless");
  const s = await session({ headless: opt.headless, newTab: opt["new-tab"] });
  const { ctx, page } = s;
  const h = helpers(ctx, page, Date.now());
  if (opt.timeout) page.setDefaultTimeout(+opt.timeout);
  const out = { url: null, title: null, signedIn: null, errors: h.rec.errors };
  try {
    if (here) { if (s.page.url() === "about:blank") out.error = "inspect -: the current tab is blank; open a page first"; }
    else await h.go(url).catch((e) => { out.error = e.message; });
    const steps = loadSteps(opt, opt.steps);
    if (steps && !out.error) await steps(h).catch((e) => { out.error = e.message.split("\n").slice(0, 4).join(" "); });
    await page.waitForTimeout(800);
    Object.assign(out, { url: page.url(), title: await page.title(), signedIn: TOKEN_KEY && APP ? !!(await pageToken(page)) : null });
    const snap = await page.locator("body").ariaSnapshot().catch((e) => `ariaSnapshot failed: ${e.message}`);
    const shot = opt.shot || path.join(os.tmpdir(), "pwrec-inspect.png");
    await page.screenshot({ path: shot });
    out.shot = shot;
    console.log(JSON.stringify(out));
    console.log(opt.full ? snap : snap.split("\n").filter((l) => INTERACTIVE.test(l)).map((l) => l.slice(0, 200)).join("\n"));
  } finally { await s.done(); }
}

async function cmdRun(file, opt) {
  const steps = loadSteps(opt, file);
  if (!steps) die("usage: run <steps.js> | run --do CODE   [--url URL] [--out DIR] [--name NAME] [--no-record] [--no-cursor] [--new-tab] [--headless]");
  const dir = path.resolve(opt.out || path.join(__dirname, "pwrecordings"));
  const name = opt.name || (file ? path.basename(file).replace(/\.[cm]?js$/, "") : "pwrec");
  fs.mkdirSync(dir, { recursive: true });
  const raw = fs.mkdtempSync(path.join(dir, `.${name}-`));
  // Headless, the first page is used (newPage() would record a second, empty video).
  const s = await session({ record: !opt["no-record"], dir: raw, headless: opt.headless, newTab: opt["new-tab"], fakeMic: opt["fake-mic"] });
  const { ctx, page } = s;
  const record = !opt["no-record"] && !s.attached;
  const t0 = Date.now(); // the video starts with the page
  const cursor = record && !opt["no-cursor"];
  if (cursor) { await ctx.addInitScript(CURSOR); await page.evaluate(CURSOR).catch(() => {}); }
  const h = helpers(ctx, page, t0, { cursor });
  if (opt.timeout) page.setDefaultTimeout(+opt.timeout);
  h.dir = dir;
  let error = null;
  try {
    if (opt.url) await h.go(opt.url);
    await steps(h);
    await page.waitForTimeout(1000);
  } catch (e) {
    error = e.message.split("\n").slice(0, 6).join("\n");
    h.log("ERROR", error);
    await page.screenshot({ path: path.join(dir, `${name}-error.png`) }).catch(() => {});
  }
  const video = record ? page.video() : null;
  await s.done();
  const result = { error, urls: h.rec.urls, captions: h.rec.captions.filter((c) => c.text), errors: h.rec.errors };
  if (video) {
    const webm = await video.path();
    const mp4 = path.join(dir, `${name}.mp4`);
    const duration = probeDuration(webm);
    burn(webm, mp4, h.rec, duration, raw);
    // A frame per caption, plus the end: the last caption's frame comes before its action finishes.
    const at = result.captions.map((c, i) => Math.min(c.t + 1.5, (result.captions[i + 1]?.t ?? duration) - 0.2));
    if (!at.length || at.at(-1) < duration - 1) at.push(duration - 0.3);
    Object.assign(result, { mp4, duration: +duration.toFixed(1), ...sheet(mp4, path.join(dir, `${name}-sheet.png`), at) });
  }
  fs.rmSync(raw, { recursive: true, force: true });
  const json = path.join(dir, `${name}.json`);
  fs.writeFileSync(json, JSON.stringify({ ...result, log: h.rec.log }, null, 1));
  console.log(JSON.stringify({
    ...result, json, captions: result.captions.length, urls: result.urls.map((u) => `${u.t}s ${u.url}`),
    errors: result.errors.slice(0, 10).map((e) => `${e.t}s ${e.n > 1 ? `x${e.n} ` : ""}${e.error.slice(0, 200)}`).concat(result.errors.length > 10 ? [`… ${result.errors.length - 10} more in ${json}`] : []),
  }, null, 1));
  if (error) process.exitCode = 1;
}

async function cmdApi([method, p, body], opt) {
  if (!method || !p) die("usage: api <METHOD> <path> [json] [--headless]");
  apiUrl(p); // Validate configuration before opening the profile.
  // In the window: a tab of its own, so your tab isn't navigated to read a token.
  const s = await session({ headless: opt.headless, newTab: true, closeTab: true });
  const h = helpers(s.ctx, s.page, Date.now());
  try {
    const out = await h.api(method.toUpperCase(), p, body === undefined ? undefined : JSON.parse(body));
    console.log(typeof out === "string" ? out : JSON.stringify(out));
    if (h.apiStatus >= 400) process.exitCode = 1;
  } finally { await s.done(); }
}

async function cmdOpen(url) {
  const owner = profileOwner();
  if (owner && !owner.attachable) die(NOT_ATTACHABLE(owner.pid));
  if (!owner) await startWindow(url);
  else if (url) {
    const s = await session({ newTab: true });
    await s.page.goto(appUrl(url));
    await s.page.bringToFront();
    await s.done();
  }
  console.log(JSON.stringify({ started: !owner, port: PORT, url: url ? appUrl(url) : null }));
}

// Frees the profile for a recording: the shared window gets CDP Browser.close (a normal shutdown, the
// session is kept); a window pwrec can't attach to (`playwright open`) gets SIGTERM. Either one is
// SIGKILLed if it still holds the profile after 10 s.
async function cmdClose() {
  const owner = profileOwner();
  if (!owner) return console.log(JSON.stringify({ closed: false, wasOpen: false }));
  let how = "SIGTERM";
  if (owner.attachable) {
    try {
      const browser = await chromium.connectOverCDP(CDP);
      await (await browser.newBrowserCDPSession()).send("Browser.close").catch(() => {});
      how = "Browser.close";
    } catch (e) { err(`CDP close failed (${e.message}): sending SIGTERM`); }
  }
  if (how === "SIGTERM") process.kill(+owner.pid, "SIGTERM");
  for (let i = 0; i < 20 && profileOwner(); i++) await sleep(500);
  if (profileOwner()) { process.kill(+owner.pid, "SIGKILL"); how += "+SIGKILL"; await sleep(1000); }
  console.log(JSON.stringify({ closed: !profileOwner(), wasOpen: true, pid: +owner.pid, how }));
}

(async () => {
  const [cmd, ...rest] = process.argv.slice(2);
  const { pos, opt } = parseArgs(rest);
  if (Object.hasOwn(opt, "env")) die("--env presets were removed; use PWREC_APP and PWREC_API");
  if (cmd === "open") await cmdOpen(pos[0]);
  else if (cmd === "close") await cmdClose();
  else if (cmd === "__window") await keepWindow(pos[0]);
  else if (cmd === "inspect") await cmdInspect(pos[0], opt);
  else if (cmd === "run") await cmdRun(pos[0], opt);
  else if (cmd === "api") await cmdApi(pos, opt);
  else if (cmd === "sheet") {
    if (!pos[0]) die("usage: sheet <video> [--at 3,10,20] [--n 6] [--out PNG]");
    const out = opt.out || pos[0].replace(/\.[^.]+$/, "") + "-sheet.png";
    console.log(JSON.stringify(sheet(pos[0], out, opt.at?.split(",").map(Number), +(opt.n || 6))));
  } else {
    const head = fs.readFileSync(__filename, "utf8").split("\n").slice(1);
    die(head.slice(0, head.findIndex((l) => !l.startsWith("//"))).map((l) => l.replace(/^\/\/ ?/, "")).join("\n"));
  }
})().catch((e) => die(e.stack || e.message));
