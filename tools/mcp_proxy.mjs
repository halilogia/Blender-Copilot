import http from "node:http";
import net from "node:net";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import crypto from "node:crypto";
import readline from "node:readline";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const REPO_ROOT = path.resolve(__dirname, "..");
const HEADLESS_SCRIPT_PATH = path.join(__dirname, "serve_mcp_headless.py");
const DEFAULT_PORT = 6590;
const HEADLESS_START_TIMEOUT_MS = 35000;
const REQUEST_TIMEOUT_MS = 120000;
const LONG_REQUEST_TIMEOUT_MS = 615000;
const PROBE_TIMEOUT_MS = 1500;

let headlessState = null; // { port, token, proc }
let headlessPromise = null;
let shuttingDown = false;

function log(...args) {
  process.stderr.write(`[blender-mcp-proxy] ${args.join(" ")}\n`);
}

function compareVersionsDesc(a, b) {
  const pa = String(a ?? "").split(/[^0-9]+/).filter(Boolean).map(Number);
  const pb = String(b ?? "").split(/[^0-9]+/).filter(Boolean).map(Number);
  const len = Math.max(pa.length, pb.length);
  for (let i = 0; i < len; i++) {
    const diff = (pb[i] ?? 0) - (pa[i] ?? 0);
    if (diff !== 0) return diff;
  }
  return String(b ?? "").localeCompare(String(a ?? ""));
}

function parseSteamLibraryVdf(content) {
  if (typeof content !== "string" || !content) return [];
  const results = [];
  const seen = new Set();
  const re = /"path"\s+"((?:\\.|[^"\\])*)"/gi;
  let match;
  while ((match = re.exec(content)) !== null) {
    const rawPath = match[1].replace(/\\(.)/g, "$1").trim();
    if (!rawPath) continue;
    const key = rawPath.replace(/[\\/]+$/, "").toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      results.push(rawPath);
    }
  }
  return results;
}

function requestTimeoutForMessage(msg) {
  const envVal = Number(process.env.BLENDER_COPILOT_MCP_TIMEOUT_MS);
  const base = Number.isFinite(envVal) && envVal > 0 ? envVal : REQUEST_TIMEOUT_MS;
  const name = msg && msg.method === "tools/call" && typeof msg.params?.name === "string"
    ? msg.params.name
    : "";
  if (name.startsWith("render_") || name === "bake_material") {
    return Math.max(base, LONG_REQUEST_TIMEOUT_MS);
  }
  return base;
}

function getBlenderConfigRoots(platform = process.platform, env = process.env, homedir = os.homedir()) {
  if (platform === "win32") {
    const appData = env.APPDATA || path.win32.join(homedir, "AppData", "Roaming");
    return [path.win32.join(appData, "Blender Foundation", "Blender")];
  }
  if (platform === "darwin") {
    return [path.posix.join(homedir, "Library", "Application Support", "Blender")];
  }
  const xdg = env.XDG_CONFIG_HOME || path.posix.join(homedir, ".config");
  return [path.posix.join(xdg, "blender")];
}

function rpcError(id, code, message) {
  return JSON.stringify({ jsonrpc: "2.0", id, error: { code, message } });
}

function getFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.once("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      srv.close((err) => (err ? reject(err) : resolve(port)));
    });
  });
}

function findFilesNamed(dir, targetName, maxDepth = 4, depth = 0, out = []) {
  if (depth > maxDepth) return out;
  let entries;
  try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch { return out; }
  for (const ent of entries) {
    const full = path.join(dir, ent.name);
    if (ent.isFile() && ent.name === targetName) out.push(full);
    else if (ent.isDirectory()) findFilesNamed(full, targetName, maxDepth, depth + 1, out);
  }
  return out;
}

function readLiveBridgeCandidates() {
  const candidates = [];

  // 1. Explicit env override
  if (process.env.BLENDER_COPILOT_MCP_URL || process.env.BLENDER_COPILOT_MCP_TOKEN) {
    const port = Number(process.env.BLENDER_COPILOT_MCP_PORT || DEFAULT_PORT);
    const url = process.env.BLENDER_COPILOT_MCP_URL || `http://127.0.0.1:${port}/mcp`;
    const token = process.env.BLENDER_COPILOT_MCP_TOKEN || "";
    if (token) candidates.push({ url, token, source: "env" });
  }

  // 2. Temp headless info file (if an external headless bridge is already running)
  try {
    const infoPath = path.join(os.tmpdir(), "blender_copilot_mcp.json");
    if (fs.existsSync(infoPath)) {
      const info = JSON.parse(fs.readFileSync(infoPath, "utf8"));
      if (info && typeof info.endpoint === "string" && typeof info.token === "string" && info.token) {
        candidates.push({ url: info.endpoint, token: info.token, source: "temp" });
      }
    }
  } catch {
    // Ignore malformed temp file
  }

  // 3. Blender user config directories (Windows %APPDATA%, macOS Application Support, Linux XDG)
  for (const blenderRoot of getBlenderConfigRoots()) {
    if (!fs.existsSync(blenderRoot)) continue;
    const files = findFilesNamed(blenderRoot, "mcp_bridge.json", 5);
    files.sort((a, b) => {
      try { return fs.statSync(b).mtimeMs - fs.statSync(a).mtimeMs; } catch { return 0; }
    });
    for (const f of files) {
      try {
        const cfg = JSON.parse(fs.readFileSync(f, "utf8"));
        if (cfg && typeof cfg.token === "string" && cfg.token) {
          const port = typeof cfg.port === "number" && cfg.port > 0 ? cfg.port : DEFAULT_PORT;
          candidates.push({ url: `http://127.0.0.1:${port}/mcp`, token: cfg.token, source: f });
        }
      } catch { /* ignore malformed config */ }
    }
  }
  return candidates;
}

async function probeLiveBridge(candidate, timeoutMs = PROBE_TIMEOUT_MS) {
  if (!candidate || typeof candidate.url !== "string" || typeof candidate.token !== "string" || !candidate.token) {
    return false;
  }
  const pingBody = JSON.stringify({ jsonrpc: "2.0", id: "__proxy_ping__", method: "ping" });
  try {
    const res = await postJsonRpc(candidate.url, candidate.token, pingBody, timeoutMs);
    if (res.status !== 200 || !res.body) return false;
    const parsed = JSON.parse(res.body);
    return Boolean(parsed) && typeof parsed === "object" && !Array.isArray(parsed)
      && !Object.prototype.hasOwnProperty.call(parsed, "error");
  } catch {
    return false;
  }
}

async function findLiveBridge(candidates = null, timeoutMs = PROBE_TIMEOUT_MS) {
  const list = candidates == null ? readLiveBridgeCandidates() : candidates;
  for (const c of list) {
    if (await probeLiveBridge(c, timeoutMs)) return c;
  }
  return null;
}

function isRunnableBlender(cmd) {
  try {
    return spawnSync(cmd, ["--version"], { timeout: 10_000, stdio: "ignore", windowsHide: true }).status === 0;
  } catch {
    return false;
  }
}

function findBlenderBin() {
  for (const envVar of [process.env.BLENDER_BIN, process.env.BLENDER_PATH]) {
    if (envVar && fs.existsSync(envVar)) return envVar;
  }
  const installPaths = [];
  if (process.platform === "win32") {
    const bfRoot = path.win32.join(process.env.ProgramFiles || "C:\\Program Files", "Blender Foundation");
    if (fs.existsSync(bfRoot)) {
      try {
        const dirs = fs.readdirSync(bfRoot, { withFileTypes: true })
          .filter((d) => d.isDirectory()).map((d) => d.name).sort(compareVersionsDesc);
        for (const d of dirs) installPaths.push(path.win32.join(bfRoot, d, "blender.exe"));
      } catch { /* ignore unreadable install root */ }
    }
  } else if (process.platform === "darwin") {
    installPaths.push(
      "/Applications/Blender.app/Contents/MacOS/Blender",
      path.posix.join(os.homedir(), "Applications", "Blender.app", "Contents", "MacOS", "Blender"),
    );
  }
  for (const p of installPaths) {
    if (fs.existsSync(p)) return p;
  }
  // Prefer PATH over Steam installs (matches official launch.mjs)
  if (isRunnableBlender("blender")) return "blender";

  const steamPaths = [];
  if (process.platform === "win32") {
    const pf86 = process.env["ProgramFiles(x86)"] || "C:\\Program Files (x86)";
    steamPaths.push(
      path.win32.join(pf86, "Steam", "steamapps", "common", "Blender", "blender.exe"),
      "C:\\Program Files\\Steam\\steamapps\\common\\Blender\\blender.exe",
    );
    const vdfPath = path.win32.join(pf86, "Steam", "steamapps", "libraryfolders.vdf");
    if (fs.existsSync(vdfPath)) {
      try {
        for (const lib of parseSteamLibraryVdf(fs.readFileSync(vdfPath, "utf8"))) {
          steamPaths.push(path.win32.join(lib, "steamapps", "common", "Blender", "blender.exe"));
        }
      } catch { /* ignore malformed VDF */ }
    }
  } else if (process.platform === "darwin") {
    steamPaths.push(path.posix.join(
      os.homedir(), "Library", "Application Support", "Steam", "steamapps", "common",
      "Blender", "Blender.app", "Contents", "MacOS", "Blender",
    ));
  } else {
    steamPaths.push(
      path.posix.join(os.homedir(), ".local", "share", "Steam", "steamapps", "common", "Blender", "blender"),
      path.posix.join(os.homedir(), ".steam", "steam", "steamapps", "common", "Blender", "blender"),
    );
  }
  for (const p of steamPaths) {
    if (fs.existsSync(p)) return p;
  }
  return null;
}

async function ensureHeadless() {
  if (headlessState?.proc && !headlessState.proc.killed && headlessState.proc.exitCode === null) {
    return headlessState;
  }
  if (headlessPromise) return headlessPromise;

  headlessPromise = (async () => {
    const blenderBin = findBlenderBin();
    if (!blenderBin) throw new Error("Blender binary not found. Set BLENDER_BIN or BLENDER_PATH, or install Blender.");
    const port = await getFreePort();
    const token = crypto.randomBytes(24).toString("hex");
    const args = ["--background", "--python", HEADLESS_SCRIPT_PATH, "--", "--port", String(port), "--token", token];
    if (process.env.BLENDER_COPILOT_EXPORT_DIR) args.push("--export-dir", process.env.BLENDER_COPILOT_EXPORT_DIR);
    if (process.env.BLENDER_COPILOT_MCP_ALLOW_GATED === "1") args.push("--allow-gated");

    log(`Starting headless Blender MCP bridge on 127.0.0.1:${port}...`);
    const proc = spawn(blenderBin, args, { cwd: REPO_ROOT, stdio: ["ignore", "pipe", "pipe"], windowsHide: true });
    const state = { port, token, proc };

    await new Promise((resolve, reject) => {
      let settled = false;
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        try { proc.kill(); } catch {}
        reject(new Error(`Headless Blender MCP bridge timed out after ${HEADLESS_START_TIMEOUT_MS}ms`));
      }, HEADLESS_START_TIMEOUT_MS);

      readline.createInterface({ input: proc.stdout }).on("line", (line) => {
        if (!settled && line.includes("MCP_READY")) {
          settled = true;
          clearTimeout(timer);
          resolve();
        } else if (line.trim()) log(`[blender] ${line}`);
      });
      readline.createInterface({ input: proc.stderr }).on("line", (line) => {
        if (line.trim()) log(`[blender:err] ${line}`);
      });
      proc.once("error", (err) => {
        if (!settled) { settled = true; clearTimeout(timer); reject(err); }
      });
      proc.once("exit", (code, signal) => {
        if (headlessState === state) headlessState = null;
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          reject(new Error(`Headless Blender exited prematurely (code=${code}, signal=${signal})`));
        }
      });
    });

    headlessState = state;
    return state;
  })();

  try { return await headlessPromise; } finally { headlessPromise = null; }
}

function postJsonRpc(urlString, token, rawBody, timeoutMs = REQUEST_TIMEOUT_MS) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlString);
    const bodyBuf = Buffer.from(rawBody, "utf8");
    const req = http.request({
      hostname: u.hostname,
      port: Number(u.port || 80),
      path: u.pathname + u.search,
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Content-Length": bodyBuf.length,
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        Connection: "close",
      },
      timeout: timeoutMs,
    }, (res) => {
      const chunks = [];
      res.on("data", (c) => chunks.push(c));
      res.on("end", () => resolve({ status: res.statusCode || 0, body: Buffer.concat(chunks).toString("utf8") }));
    });
    req.on("timeout", () => req.destroy(new Error(`HTTP request timed out after ${timeoutMs}ms`)));
    req.on("error", reject);
    req.write(bodyBuf);
    req.end();
  });
}

async function forwardMessage(rawLine) {
  let msg;
  try { msg = JSON.parse(rawLine); } catch { return rpcError(null, -32700, "Parse error"); }

  const hasId = msg && typeof msg === "object" && Object.prototype.hasOwnProperty.call(msg, "id");
  const isNotification = msg && typeof msg === "object" && !hasId;
  const reqId = hasId ? msg.id : null;
  const timeoutMs = requestTimeoutForMessage(msg);

  try {
    // 1. Prefer an already-running live Blender GUI bridge if reachable and authenticated
    const live = await findLiveBridge();
    if (live) {
      try {
        const res = await postJsonRpc(live.url, live.token, rawLine, timeoutMs);
        if (res.status === 202 || isNotification) return null;
        if (res.status === 401) {
          return rpcError(reqId, -32001, "Live Blender MCP bridge rejected bearer token (401)");
        }
        if (res.status >= 200 && res.status < 500 && res.body) return res.body;
      } catch (err) {
        if (err && err.code !== "ECONNREFUSED") throw err;
      }
    }

    // 2. Respect explicit opt-out from headless fallback
    if (process.env.BLENDER_COPILOT_MCP_NO_HEADLESS === "1") {
      if (isNotification) return null;
      return rpcError(
        reqId,
        -32000,
        "No live Blender Copilot MCP bridge responded and headless fallback is disabled "
          + "(BLENDER_COPILOT_MCP_NO_HEADLESS=1). Open Blender and start the Blender Copilot MCP bridge.",
      );
    }

    // 3. Fallback: auto-spawn headless Blender MCP bridge
    const hl = await ensureHeadless();
    const res = await postJsonRpc(`http://127.0.0.1:${hl.port}/mcp`, hl.token, rawLine, timeoutMs);
    if (res.status === 202 || isNotification) return null;
    if (res.status >= 200 && res.status < 500 && res.body) return res.body;
    throw new Error(`Headless Blender MCP returned HTTP ${res.status}: ${res.body}`);
  } catch (err) {
    if (isNotification) return null;
    return rpcError(reqId, -32603, err instanceof Error ? err.message : String(err));
  }
}

function cleanup() {
  if (shuttingDown) return;
  shuttingDown = true;
  if (headlessState?.proc && !headlessState.proc.killed && headlessState.proc.exitCode === null) {
    try { headlessState.proc.kill(); } catch {}
  }
}

function isMainModule() {
  if (!process.argv[1]) return false;
  const entry = path.resolve(process.argv[1]);
  const self = path.resolve(__filename);
  return process.platform === "win32" ? entry.toLowerCase() === self.toLowerCase() : entry === self;
}

function startMain() {
  const onStop = () => { cleanup(); process.exit(0); };
  process.on("SIGINT", onStop);
  process.on("SIGTERM", onStop);
  process.on("exit", cleanup);

  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  const pending = new Set();
  rl.on("line", (line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    const p = forwardMessage(trimmed)
      .then((reply) => { if (reply) process.stdout.write(reply + "\n"); })
      .finally(() => pending.delete(p));
    pending.add(p);
  });
  rl.on("close", async () => {
    await Promise.allSettled([...pending]);
    cleanup();
    process.exit(0);
  });
}

export {
  parseSteamLibraryVdf, compareVersionsDesc, requestTimeoutForMessage,
  getBlenderConfigRoots, probeLiveBridge, findLiveBridge, findBlenderBin,
};

if (isMainModule()) startMain();
