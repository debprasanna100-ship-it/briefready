import { defineConfig } from '@playwright/test'

const port = Number(process.env.BR_TEST_PORT || 4176)
const baseURL = 'http://127.0.0.1:' + port
export default defineConfig({
  testDir: './tests',
  use: { baseURL, channel: process.platform === 'win32' ? 'msedge' : undefined },
  webServer: {
    command: 'npm run build && npm run preview -- --host 127.0.0.1 --port ' + port + ' --strictPort' +
      (port === 4176 ? '' : ' --bypass-lock'),
    url: baseURL,
  },
})
