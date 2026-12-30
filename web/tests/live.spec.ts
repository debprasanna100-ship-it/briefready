import { expect, test } from '@playwright/test'
import { sample } from '../src/sample'

test('live browser analysis tracks edited page count', async ({ page }, info) => {
  test.skip(process.env.BRIEFREADY_LIVE !== '1', 'Requires the local backend and Groq quota')
  test.setTimeout(240000)
  const calls: string[] = []
  const expectedCalls: string[] = []
  page.on('request', request => {
    if (request.url().endsWith('/api/analyze')) calls.push(request.postDataJSON().text)
  })
  await page.goto('/')
  for (const [word, value] of [['five', '5'], ['seven', '7']]) {
    if (word === 'seven') {
      // Each analysis can consume most of the account's one-minute token budget.
      await page.waitForTimeout(61000)
      page.once('dialog', dialog => dialog.accept())
      await page.getByRole('button', { name: 'New Brief' }).click()
      await page.setViewportSize({ width: 390, height: 844 })
    }
    await page.getByText('Try Sample').click()
    const text = sample.replace('five', word)
    if (word === 'seven') await page.locator('#request').fill(text)
    const response = page.waitForResponse('**/api/analyze', { timeout: 40000 })
    await page.getByRole('button', { name: 'Analyze Request' }).click()
    let result = await response
    expectedCalls.push(text)
    if (result.status() === 429) {
      const delay = Number(result.headers()['retry-after'])
      expect(delay).toBeGreaterThan(0)
      expect(delay).toBeLessThanOrEqual(61)
      await expect(page.getByRole('alert')).toContainText('Please try again')
      await expect(page.locator('#request')).toHaveValue(text)
      // Respect the server's rate limit before explicitly retrying once.
      await page.waitForTimeout((delay + 2) * 1000)
      const retry = page.waitForResponse('**/api/analyze', { timeout: 40000 })
      await page.getByRole('button', { name: 'Retry' }).click()
      result = await retry
      expectedCalls.push(text)
    }
    expect(result.status()).toBe(200)
    await expect(page.locator('.source-text')).toHaveText('“' + text + '”')
    await expect(page.locator('#finding-page_count')).toContainText(word)
    await expect(page.locator('.brand')).toContainText(value + '-Page')
    await expect(page.getByText('2/6 confirmed (33.3%)')).toBeVisible()
    await expect(page.locator('#draft')).toHaveValue(new RegExp('Page count: ' + value))
    await page.screenshot({ path: info.outputPath(word + '.png'), fullPage: true })
  }
  expect(calls).toEqual(expectedCalls)
})
