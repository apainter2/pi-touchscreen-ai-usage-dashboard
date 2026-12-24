// Capture documentation screenshots from the demo server at exactly 800 x 480.
// Usage: NODE_PATH=<folder with playwright> node scripts/capture_screenshots.cjs [output folder]
// Set CHROMIUM_PATH to use an installed browser.
const { spawn } = require('node:child_process')
const path = require('node:path')
const { chromium } = require('playwright')

const NOW = Date.UTC(2030, 0, 9, 14, 30)
const PORT = 8790
const out = path.resolve(process.argv[2] || 'docs/screenshots')
const base = `http://127.0.0.1:${PORT}`
const shots = [
  ['online', [['dashboard-24-hours'], ['dashboard-5-days', p => p.click('#days')],
    ['information', p => p.click('#info-button'), '/'], ['display-settings', p => p.click('#display-button'), '/'],
    ['pc-preview', null, '/preview']]],
  ['offline', [['gateway-offline']]],
  ['reset', [['allowance-after-reset']]],
  ['many', [['many-models'], ['model-details', p => p.click('#models-codex')]]],
  ['stale', [['stale-data']]],
  ['empty', [['no-data']]],
  ['pounds', [['costs-in-pounds', p => p.click('#days')]]],
  ['dollars', [['costs-in-dollars']]],
]

async function waitForServer() {
  for (let i = 0; i < 100; i++) {
    try { if ((await fetch(base + '/api/dashboard')).ok) return } catch {}
    await new Promise(r => setTimeout(r, 100))
  }
  throw new Error('demo server did not start')
}

async function open(browser, target) {
  const preview = target === '/preview'
  const context = await browser.newContext({
    viewport: preview ? { width: 1100, height: 720 } : { width: 800, height: 480 }, hasTouch: true })
  const page = await context.newPage()
  page.on('pageerror', e => { console.error('page error:', e.message); process.exitCode = 1 })
  page.on('console', m => { if (m.type() === 'error') { console.error('console:', m.text()); process.exitCode = 1 } })
  await page.clock.setFixedTime(NOW)
  await page.goto(base + target, { waitUntil: 'networkidle' })
  await page.evaluate(() => document.fonts.ready)
  return { context, page }
}

// Report anything that overflows the panel or is too small to touch.
const audit = () => {
  const found = []
  const root = document.documentElement
  if (root.scrollWidth > innerWidth || root.scrollHeight > innerHeight)
    found.push(`page scrolls: ${root.scrollWidth} x ${root.scrollHeight}`)
  const open = document.querySelector('dialog[open]')
  for (const el of (open || document).querySelectorAll('*')) {
    const box = el.getBoundingClientRect()
    if (!box.width || !box.height || el.closest('.visually-hidden') || getComputedStyle(el).visibility === 'hidden') continue
    const name = el.id || el.className?.baseVal || el.className || el.tagName
    if (!open && (box.right > innerWidth + 0.5 || box.bottom > innerHeight + 0.5)) found.push(`outside: ${name}`)
    if (el.matches('button, [role=button], a, input, [role=switch]') && (box.width < 43.5 || box.height < 43.5))
      found.push(`small target: ${name} ${box.width.toFixed(0)} x ${box.height.toFixed(0)}`)
    if (!el.children.length && el.scrollWidth > el.clientWidth + 1 && el.clientWidth && getComputedStyle(el).textOverflow !== 'ellipsis')
      found.push(`clipped text: ${name} "${el.textContent.trim().slice(0, 40)}"`)
  }
  return found
}

async function main() {
  require('node:fs').mkdirSync(out, { recursive: true })
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined })
  for (const [scenario, list] of shots) {
    const server = spawn('python3', [path.join(__dirname, 'demo_server.py'), '--scenario', scenario, '--port', PORT], { stdio: ['ignore', 'ignore', 'inherit'] })
    const ended = new Promise(r => server.once('exit', r))
    try {
      await waitForServer()
      for (const [name, action, target = '/'] of list) {
        const { context, page } = await open(browser, target)
        if (action) { await action(page); await page.waitForTimeout(300) }
        await page.screenshot({ path: path.join(out, name + '.png') })
        const problems = target === '/' ? await page.evaluate(audit) : []
        console.log(name, problems.length ? problems : 'ok')
        if (problems.length) process.exitCode = 1
        await context.close()
      }
    } finally { server.kill(); await ended }
  }
  await browser.close()
}

main().catch(e => { console.error(e); process.exitCode = 1 })
