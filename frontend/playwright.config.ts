import { defineConfig, devices } from "@playwright/test";
import { existsSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

// Browser tests run against the real backend serving the built UI (npm run build first), on seeded data
// (e2e/seed.py builds it through the tool layer, without a model). The model is "configured" to an address that
// refuses connections, so nothing here can reach a real provider or spend quota.
const PORT = Number(process.env.E2E_PORT ?? 8020);
// The repository's virtualenv if there is one (paths are relative to the repo root, the web server's cwd).
const ROOT = fileURLToPath(new URL("..", import.meta.url));
const VENV_PYTHON = process.platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python";
const PYTHON = process.env.PYTHON
  ?? (existsSync(path.join(ROOT, VENV_PYTHON)) ? VENV_PYTHON : process.platform === "win32" ? "python" : "python3");
const DATA_DIR = path.join(os.tmpdir(), "resolver-e2e");

export default defineConfig({
  testDir: "e2e",
  // One server, one database: tests that change state (merging a PR, moving a ticket) run in a fixed order.
  workers: 1,
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    // CI uses Playwright's Chromium; locally E2E_CHANNEL=msedge (or chrome) reuses an installed browser.
    channel: process.env.E2E_CHANNEL || undefined,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], channel: process.env.E2E_CHANNEL || undefined } }],
  webServer: {
    command: `${PYTHON} frontend/e2e/seed.py && ${PYTHON} -m uvicorn resolver.main:app --host 127.0.0.1 --port ${PORT}`,
    cwd: "..",
    url: `http://127.0.0.1:${PORT}/api/health`,
    reuseExistingServer: false,
    timeout: 180_000,
    stdout: "ignore",
    stderr: "pipe",
    env: {
      RESOLVER_DATA_DIR: DATA_DIR,
      BACKGROUND_WORKERS: "false",
      LLM_PROVIDER: "openai_compatible",
      LLM_BASE_URL: "http://127.0.0.1:9/v1",
      LLM_MODEL: "e2e-model",
      LLM_API_KEY: "e2e-not-a-real-key",
      GEMINI_API_KEY: "",
      LLM_MAX_RETRIES: "0",
      LLM_MIN_INTERVAL_S: "0",
      LLM_TIMEOUT_S: "3",
      EMBEDDINGS_ENABLED: "false",
      DEMO_EXAMPLES: "false",
      PUBLIC_MODE: "false",
      RATE_LIMIT_WRITES_PER_MINUTE: "0",
    },
  },
});
