import { expect, test } from '@playwright/test'
import { findings, sample } from '../src/sample'
import type { Analysis, Project } from '../src/api'

function fixture(project: Project = 'website'): Analysis {
  return {
    detected_type: 'website', effective_type: project,
    findings: findings.map(f => ({ ...f, value: f.id === 'page_count' ? '5' : null })),
    questions: [{ text: 'Which pages?', priority: 'high', finding_ids: ['page_names'] }],
    readiness: project === 'website' ? { confirmed: 2, total: 6, percent: 33.3 } : null,
    draft: { brief: project + ' draft', checklist: [{ id: 'task', text: project + ' task', checked: false }] },
  }
}

for (const width of [1440, 1280, 768, 390, 320]) {
  test('Sample workspace at ' + width, async ({ page }, info) => {
    const apiCalls: string[] = []
    await page.route('**/api/analyze', route => {
      const { text, mode } = route.request().postDataJSON()
      if (text !== sample) return route.fulfill({ status: 503, json: {} })
      return route.fulfill({ json: fixture(mode === 'general' ? 'general' : 'website') })
    })
    page.on('request', r => { if (r.url().includes('/api/')) apiCalls.push(r.url()) })
    await page.setViewportSize({ width, height: width >= 768 ? 1024 : 844 })
    await page.goto('/')
    const button = (name: string) => page.getByRole('button', { name, exact: true })
    async function capture(screen: string) {
      await page.evaluate(() => document.fonts.ready)
      await page.mouse.move(0, 0)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
      await page.screenshot({ path: info.outputPath(screen + '.png'), fullPage: true })
    }
    await expect(button('Try Sample')).toBeVisible()
    await capture('new')
    await button('Try Sample').click()
    await expect(page.getByRole('textbox')).toHaveValue(sample)
    await expect(page.getByText('Not yet analyzed', { exact: false })).toBeVisible()
    expect(apiCalls).toHaveLength(0)
    await button('Analyze Request').click()
    await expect(page.getByText('2/6 confirmed (33.3%)')).toBeVisible()
    expect(apiCalls).toHaveLength(1)
    await capture('review')
    await button('modern').click()
    await expect(page.locator('#finding-design')).toHaveClass(/selected/)
    if (width >= 768) await button('Brief & checklist').click()
    else await page.getByRole('link', { name: 'Brief', exact: true }).click()
    const draft = page.getByRole('textbox')
    await draft.fill('Updated scope')
    await page.getByRole('checkbox').first().check()
    await page.getByRole('combobox').selectOption('general')
    await expect(page.getByText('2/6 confirmed (33.3%)')).toHaveCount(0)
    await page.getByRole('combobox').selectOption('website')
    await expect(page.getByText('2/6 confirmed (33.3%)')).toBeVisible()
    expect(apiCalls).toHaveLength(2)
    await expect(draft).toHaveValue('Updated scope')
    await expect(page.getByRole('checkbox').first()).toBeChecked()
    const download = page.waitForEvent('download')
    await page.getByText('Download Markdown').click()
    expect((await download).suggestedFilename()).toBe('briefready.md')
    page.once('dialog', dialog => dialog.accept())
    await button('New Brief').click()
    await expect(page.getByRole('textbox')).toHaveValue('')
    await page.getByRole('textbox').fill('A different project')
    await button('Analyze Request').click()
    await expect(page.getByRole('alert')).toContainText('unavailable')
    await expect(page.getByRole('textbox')).toHaveValue('A different project')
  })
}

test('edited input supersedes a pending request', async ({ page }) => {
  let release!: () => void
  const waiting = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/analyze', async route => {
    if (route.request().postDataJSON().text === sample) {
      await waiting
      await route.fulfill({ json: fixture() })
    } else {
      await route.fulfill({ json: { ...fixture('general'), detected_type: 'general',
        findings: [{ id: 'logo', status: 'confirmed', label: 'Design', reason: 'Specified',
          value: 'logo', evidence: [{ quote: 'logo', start: 3, end: 7 }] }], questions: [] } })
    }
  })
  await page.goto('/')
  await page.getByText('Try Sample').click()
  const first = page.waitForRequest('**/api/analyze')
  await page.getByRole('button', { name: 'Analyze Request' }).click()
  await first
  await expect(page.getByRole('status')).toBeVisible()
  await page.locator('#request').fill('😀 logo design')
  await page.getByRole('button', { name: 'Analyze Request' }).click()
  await expect(page.getByText('General review')).toBeVisible()
  release()
  await page.waitForLoadState('networkidle')
  await expect(page.locator('.source-text')).toHaveText('“😀 logo design”')
  await expect(page.locator('.segments')).toHaveCount(0)
})

test('failed override retains the draft, supports retry and handles shared quotes', async ({ page }) => {
  let calls = 0
  await page.route('**/api/analyze', route => {
    if (++calls === 2) return route.fulfill({ status: 429, json: { retry_after_seconds: 2 } })
    const data = fixture(calls === 1 ? 'website' : 'general')
    data.findings[0].evidence = [...findings[0].evidence, ...findings[2].evidence]
    return route.fulfill({ json: data })
  })
  await page.goto('/')
  await page.getByText('Try Sample').click()
  await page.getByRole('button', { name: 'Analyze Request' }).click()
  await expect(page.locator('.source-text')).toHaveText('“' + sample + '”')
  await page.getByRole('button', { name: 'modern', exact: true }).click({ clickCount: 2 })
  await expect(page.locator('#finding-design')).toHaveClass(/selected/)
  await page.getByText('Brief & checklist').first().click()
  await page.locator('#draft').fill('My exact draft')
  await page.getByRole('combobox').selectOption('general')
  await expect(page.getByRole('alert')).toContainText('2 seconds')
  await expect(page.getByRole('alert')).toContainText('request and edits are still here')
  expect(calls).toBe(2)
  await expect(page.getByRole('combobox')).toHaveValue('auto')
  await expect(page.locator('#draft')).toHaveValue('My exact draft')
  await page.getByText('Retry', {exact: true}).click()
  await expect(page.getByText('General review')).toBeVisible()
  await expect(page.locator('#draft')).toHaveValue('My exact draft')
})

test('capacity errors keep the full input and never resubmit automatically', async ({ page }) => {
  let calls = 0
  await page.route('**/api/analyze', route => {
    calls++
    return route.fulfill(calls === 1
      ? { status: 429, json: { retry_after_seconds: 3600 } }
      : { status: 422, json: { code: 'provider_size' } })
  })
  await page.goto('/')
  await expect(page.getByText(/xKiro or Groq/)).toBeVisible()
  await expect(page.getByText(/Google Gemini/)).toHaveCount(0)
  const text = '😀'.repeat(9999) + 'X'
  const input = page.locator('#request')
  await input.fill(text + 'Y')
  await page.getByRole('button', {name: 'Analyze Request'}).click()
  await expect(page.getByRole('alert')).toContainText('10,000')
  expect(calls).toBe(0)
  await input.fill(text)
  await page.getByRole('button', {name: 'Analyze Request'}).click()
  await expect(page.getByRole('alert')).toContainText('Please try again after')
  await expect(input).toHaveValue(text)
  expect(calls).toBe(1)
  await page.getByText('Retry', {exact: true}).click()
  await expect(page.getByRole('alert')).toContainText('shorten')
  await expect(input).toHaveValue(text)
  expect(calls).toBe(2)
})

test('unverified response gives manual retry timing without losing edits', async ({ page }) => {
  let calls = 0
  await page.route('**/api/analyze', route => ++calls === 1
    ? route.fulfill({ json: fixture('website') })
    : route.fulfill({ status: 502, json: {
      code: 'invalid_analysis', retry_after_seconds: 59, message: 'untrusted provider message',
    } }))
  await page.goto('/')
  await page.getByText('Try Sample').click()
  await page.getByRole('button', { name: 'Analyze Request' }).click()
  await page.getByText('Brief & checklist').first().click()
  await page.locator('#draft').fill('Preserve this manual edit')
  await page.getByRole('combobox').selectOption('general')
  await expect(page.getByRole('alert')).toContainText('could not be verified')
  await expect(page.getByRole('alert')).toContainText('59 seconds')
  await expect(page.getByRole('alert')).not.toContainText('untrusted')
  await expect(page.locator('#draft')).toHaveValue('Preserve this manual edit')
  await expect(page.getByRole('combobox')).toHaveValue('auto')
  await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible()
  expect(calls).toBe(2)
})

test('keyboard navigation, reduced motion and exact overlapping evidence', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const text = '😀 logo, design.'
  const data = fixture('general')
  data.findings = data.findings.slice(0, 2)
  data.findings[0].evidence = [{ start: 3, end: 8, quote: 'logo,' }]
  data.findings[1].evidence = [{ start: 7, end: 15, quote: ', design' }]
  data.questions = []
  await page.route('**/api/analyze', route => route.fulfill({ json: data }))
  await page.setViewportSize({ width: 320, height: 700 })
  await page.goto('/')
  await page.keyboard.press('Tab')
  const type = page.getByRole('combobox', { name: 'Project type' })
  await expect(type).toBeFocused()
  await expect(type).toHaveCSS('outline-style', 'solid')
  await type.selectOption('general')
  await expect(page.locator('.sheet')).toHaveCSS('animation-name', 'none')
  await page.getByRole('textbox', { name: 'Client request' }).fill(text)
  await page.getByRole('button', { name: 'Analyze Request' }).press('Enter')
  await expect(page.locator('.workspace')).toHaveCSS('animation-name', 'none')
  const source = page.locator('.source-text')
  expect(await source.textContent()).toBe('“' + text + '”')
  expect(await source.locator('button').allTextContents()).toEqual(['logo', ' design'])
  const group = page.getByRole('button', { name: 'Confirmed 2 of 2' })
  await group.press('Space')
  await expect(group).toHaveAttribute('aria-expanded', 'false')
  await source.getByRole('button', { name: 'logo' }).press('Enter')
  await expect(group).toHaveAttribute('aria-expanded', 'true')
  await expect(page.locator('#finding-page_count')).toHaveClass(/selected/)
  await expect(page.locator('#finding-page_count')).toContainText('“logo,”')
})

test('clipboard actions and responsive title survive resizing', async ({ page }) => {
  await page.addInitScript(() => {
    let contents = ''
    Object.defineProperty(navigator, 'clipboard', { value: {
      writeText: async (text: string) => { contents = text },
      readText: async () => contents,
    } })
  })
  await page.route('**/api/analyze', route => route.fulfill({ json: fixture() }))
  await page.goto('/')
  await page.evaluate(value => navigator.clipboard.writeText(value), sample)
  await page.getByRole('button', { name: 'Paste Request' }).click()
  await expect(page.locator('#request')).toHaveValue(sample)
  await page.getByRole('button', { name: 'Analyze Request' }).click()
  const title = page.getByRole('heading', { level: 1 })
  await expect(title).toHaveText('5-Page Website Brief')
  for (const width of [1440, 1100, 1024, 768, 767, 390, 320]) {
    await page.setViewportSize({ width, height: 900 })
    await expect(page.getByRole('combobox')).toHaveCount(1)
    expect(await title.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight)).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
  await page.getByRole('button', { name: 'Copy all (1)' }).click()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('Which pages?')
  await page.locator('#draft').fill('Edited scope')
  await page.getByRole('button', { name: 'Copy Brief' }).click()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('Edited scope')
})
