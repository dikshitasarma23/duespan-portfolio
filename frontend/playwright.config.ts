import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./browser",
  outputDir: process.env.BROWSER_OUTPUT_DIR ?? "/evidence",
  use: {
    baseURL: "https://localhost:8443",
    browserName: "chromium",
    trace: "off",
  },
  workers: 1,
});
