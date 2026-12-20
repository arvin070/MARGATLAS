/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev: the API (M14, default http://127.0.0.1:8765) is proxied under /api so no CORS is needed.
// Build: the dashboard is served by the API itself at /app (MARGATLAS_FRONTEND_DIST), API calls go to the origin.
const api = process.env.MARGATLAS_API ?? "http://127.0.0.1:8765";

export default defineConfig({
  base: "/app/",
  plugins: [react()],
  build: {
    chunkSizeWarningLimit: 1100,
    rollupOptions: { output: { manualChunks: { maplibre: ["maplibre-gl"] } } },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: { "/api": { target: api, changeOrigin: true, rewrite: (p) => p.replace(/^\/api/, "") } },
  },
  test: {
    environment: "jsdom",
    include: ["tests/unit/**/*.test.{ts,tsx}"],
    setupFiles: ["tests/unit/setup.ts"],
  },
});
