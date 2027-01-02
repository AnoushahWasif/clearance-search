import { defineConfig, devices } from '@playwright/test';

// The real app, database and search. Only the language model is a stand-in: see e2e/model.ts.
export default defineConfig({
  testDir: 'e2e',
  forbidOnly: true,
  workers: 1,
  timeout: 90_000,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: { ...devices['Desktop Chrome'], baseURL: 'http://localhost:8000', trace: 'retain-on-failure' },
  webServer: [
    { command: 'node e2e/model.ts', url: 'http://127.0.0.1:11500', timeout: 20_000 },
    {
      command: 'uv run --no-dev uvicorn --factory clearance_search.web:from_env',
      cwd: '..',
      url: 'http://localhost:8000',
      env: { OLLAMA_URL: 'http://127.0.0.1:11500' },
      timeout: 60_000,
    },
  ],
});
