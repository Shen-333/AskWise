import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "./tests",
  testMatch: "**/*.live.ts",
  outputDir: "test-results/live",
  workers: 1,
  timeout: 360000,
  expect: { timeout: 90000 },
  use: {
    channel: "msedge",
    baseURL: "http://127.0.0.1:5174",
    viewport: { width: 1280, height: 800 },
  },
});
