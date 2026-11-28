import path from 'node:path'
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// Smoke tests for the pages people read most: do they render, and do they
// say so when the API cannot be reached. No services, no network: fetch is
// stubbed per test (src/test/fetch.js).
export default defineConfig({
  plugins: [react()],
  resolve: { alias: { '@': path.resolve(import.meta.dirname, './src') } },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{js,jsx}', '*.test.js'],
    setupFiles: ['./src/test/setup.js'],
  },
})
