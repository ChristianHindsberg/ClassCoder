/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The API checks that a WebSocket's Origin matches its Host header, so the proxy must keep the
// browser's Host header (no changeOrigin). API_URL overrides the API address for local runs.
const apiUrl = process.env.API_URL ?? "http://localhost:8000";
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: apiUrl, ws: true },
    },
  },
  build: {
    // Monaco is about 3 MB; it is only loaded by the editor and replay pages (lazy routes).
    chunkSizeWarningLimit: 4000,
  },
  test: {
    environment: "node",
    include: ["src/**/*.test.ts"],
  },
});
