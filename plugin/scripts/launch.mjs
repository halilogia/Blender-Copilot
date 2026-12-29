import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const candidates = [
  path.resolve(__dirname, "../../tools/mcp_proxy.mjs"),
  process.env.BLENDER_COPILOT_REPO
    ? path.join(process.env.BLENDER_COPILOT_REPO, "tools", "mcp_proxy.mjs")
    : null,
].filter(Boolean);

const proxyPath = candidates.find((candidate) => fs.existsSync(candidate));

if (!proxyPath) {
  process.stderr.write(
    "[blender-copilot] ERROR: Could not locate tools/mcp_proxy.mjs. " +
      "Set BLENDER_COPILOT_REPO to your Blender Copilot repository path and try again.\n"
  );
  process.exit(1);
}

const child = spawn(process.execPath, [proxyPath, ...process.argv.slice(2)], {
  stdio: "inherit",
  windowsHide: true,
});

const forwardSignal = (signal) => {
  if (!child.killed) {
    child.kill(signal);
  }
};

process.on("SIGINT", () => forwardSignal("SIGINT"));
process.on("SIGTERM", () => forwardSignal("SIGTERM"));

child.on("error", (err) => {
  process.stderr.write(`[blender-copilot] ERROR: Failed to launch MCP proxy: ${err.message}\n`);
  process.exit(1);
});

child.on("exit", (code, signal) => {
  process.exit(code ?? (signal ? 1 : 0));
});
