import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
export default defineConfig({
  plugins: [react()],
  cacheDir: process.env.ASKWISE_E2E
    ? "node_modules/.vite-tests-" + process.env.ASKWISE_E2E
    : "node_modules/.vite",
  server: {
    proxy: {
      "/api":
        "http://127.0.0.1:" + Number(process.env.ASKWISE_API_PORT || 8000),
    },
  },
});
