import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "./tests",
  timeout: 45000,
  use: {
    channel: process.env.CI ? undefined : "msedge",
    baseURL: "http://127.0.0.1:5193",
    viewport: { width: 1280, height: 800 },
  },
  webServer: [
    {
      command:
        "npm run dev -- --host 127.0.0.1 --port 5193 --strictPort --bypass-lock",
      url: "http://127.0.0.1:5193",
      env: { VITE_MODE: "mock", ASKWISE_E2E: "1" },
    },
    {
      command:
        "npm run dev -- --host 127.0.0.1 --port 5194 --strictPort --bypass-lock",
      url: "http://127.0.0.1:5194",
      env: { VITE_MODE: "live", ASKWISE_E2E: "audio", ASKWISE_API_PORT: "1" },
    },
  ],
});
