import { defineConfig } from "vitest/config";

// Frontend-backend integration: runs the dashboard's API client against a REAL running M14 backend
// (scripts/dashboard_stack.py). MARGATLAS_STACK points at its stack.json.
export default defineConfig({
  test: {
    environment: "node",
    include: ["tests/integration/**/*.test.ts"],
    testTimeout: 30000,
    fileParallelism: false,
  },
});
