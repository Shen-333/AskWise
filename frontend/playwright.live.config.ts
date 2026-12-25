import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "./tests",
  testMatch: "**/*.live.ts",
  outputDir: "test-results/live",
  workers: 1,
  webServer: process.env.ASKWISE_LIVE_SCHEMA
    ? {
        command:
          "npm run dev -- --host 127.0.0.1 --strictPort --bypass-lock --port " +
          Number(process.env.ASKWISE_WEB_PORT || 5174),
        url: "http://127.0.0.1:" + Number(process.env.ASKWISE_WEB_PORT || 5174),
        env: { VITE_MODE: "live", ASKWISE_E2E: "1" },
        reuseExistingServer: false,
      }
    : undefined,
  timeout: 360000,
  expect: { timeout: 90000 },
  use: {
    channel: "msedge",
    baseURL: "http://127.0.0.1:" + (process.env.ASKWISE_WEB_PORT || "5174"),
    viewport: { width: 1280, height: 800 },
  },
});
