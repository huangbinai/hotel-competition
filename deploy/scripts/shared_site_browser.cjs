// Launched only by shared_site_smoke.py, using ephemeral loopback credentials via stdin.
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { chromium } = require('playwright')
const { origin, pin, manager, backend, token, staff, nginx } = JSON.parse(readFileSync(0, 'utf8'))

async function exercise(browser) {
  assert.match(origin, /^https:\/\/127\.0\.0\.1:\d+$/)
  assert.ok(Number.isInteger(backend) && backend > 0 && backend < 65536)
  const base = origin + '/hotel'
  const context = await browser.newContext({ serviceWorkers: 'block' })
  context.setDefaultTimeout(10000)
  const failures = []
  const resources = new Set()
  await context.route('**/*', route => {
    if (route.request().url().startsWith(base + '/')) return route.continue()
    failures.push('unexpected origin or path')
    return route.abort()
  })
  context.on('response', response => {
    const path = new URL(response.url()).pathname
    if (response.status() >= 400) failures.push(`${path} ${response.status()}`)
    if (response.ok()) resources.add(path)
  })
  context.on('page', page => page.on('pageerror', error => failures.push(error.name)))
  const page = await context.newPage()
  const button = name => page.getByRole('button', { name, exact: true })
  const frame = page.frameLocator('iframe')
  const visible = loc => loc.waitFor({ state: 'visible' })
  const dashboardUrl = base.replace('https:', 'wss:') + '/ws/dashboard'
  let snapshots = 0
  page.on('websocket', ws => {
    if (ws.url() !== dashboardUrl) failures.push('unexpected WebSocket path')
    ws.on('framereceived', ({ payload }) => {
      if (JSON.parse(payload).type === 'dashboard.snapshot') snapshots++
    })
  })
  await page.goto(base + '/lobby#rooms')
  await page.locator('#password').fill(manager)
  await page.locator('form button[type=submit]').click()
  await page.waitForURL(base + '/lobby#rooms')
  await visible(frame.locator('html[data-embed-tab=rooms] #rooms'))
  await visible(frame.locator('#rooms:not([hidden])'))
  await button('PMS 前台登录').click()
  await frame.locator('#password').fill(staff)
  await frame.locator('#signIn').click()
  await visible(button('前台已登录'))
  const cookie = (await context.cookies()).find(item => item.name === 'hotel_b_staff')
  assert.ok(cookie && cookie.httpOnly && cookie.secure && cookie.sameSite === 'Strict')
  assert.equal(cookie.path, '/hotel/pms/api')
  assert.equal((await context.cookies(base + '/api/health')).length, 0)
  console.log('[PASS] Dashboard deep link, PMS login, scoped Secure / HttpOnly / SameSite cookie')

  const pmsDocument = await frame.locator('html').elementHandle()
  const desktop = page.viewportSize()
  await page.setViewportSize({ width: 390, height: 844 })
  await button('酒店速查').click()
  const lookup = page.getByRole('dialog', { name: '酒店速查' })
  const search = lookup.getByRole('searchbox')
  for (const [word, answer] of [['2号包厢', '测试位置甲'], ['VIP12', '测试位置乙'], ['13F', '测试位置乙']]) {
    await search.fill(word)
    await visible(lookup.getByText(answer, { exact: true }))
    assert.equal(await lookup.locator('article').count(), 1)
  }
  assert.ok(await lookup.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().right <= window.innerWidth))
  await button('关闭酒店速查').click()
  await page.setViewportSize(desktop)
  assert.ok(await pmsDocument.evaluate(el => el.isConnected))
  await visible(button('前台已登录'))
  console.log('[PASS] Authenticated hotel lookup, exact room and floor search, mobile width, preserved PMS session')

  for (const [name, tab, section] of [
    ['前台与订单', 'lobby', '#orders'], ['房态管理', 'rooms', '#rooms'],
    ['派单记录', 'tasks', '#tasks'], ['耗材补货', 'supplies', '#supplies']
  ]) {
    await button(name).click()
    await page.waitForURL(`${base}/lobby#${tab}`)
    await visible(frame.locator(`html[data-embed-tab=${tab}] ${section}`))
    await visible(button('前台已登录'))
  }
  await button('刷新数据').click()
  await visible(page.locator('iframe[src$="&r=1#supplies"]'))
  await visible(frame.locator('html[data-embed-tab=supplies] #supplies'))
  await visible(button('前台已登录'))
  const wsReady = page.waitForEvent('websocket', ws => ws.url() === dashboardUrl)
  await page.reload()
  const ws = await wsReady
  await visible(frame.locator('html[data-embed-tab=supplies] #supplies'))
  await visible(button('前台已登录'))
  await button('活动与节假日').click()
  await visible(frame.locator('#activities[open] .act-body input').first())
  await frame.locator('#activities .act-close').click()
  const standalone = await context.newPage()
  await standalone.goto(base + '/pms/')
  await visible(standalone.getByRole('button', { name: '退出登录' }))
  assert.equal(await standalone.locator('html').getAttribute('data-embed-tab'), null)
  await standalone.close()
  await button('前台已登录').click()
  await visible(button('PMS 前台登录'))
  assert.ok(!(await context.cookies()).some(item => item.name === 'hotel_b_staff'))
  assert.equal([...resources].filter(path => path.startsWith('/hotel/pms/static/i18n/')).length, 4)
  assert.equal([...resources].filter(path => /^\/hotel\/pms\/static\/(css|js)\//.test(path)).length, 9)
  assert.ok(resources.has('/hotel/pms/api/staff/activities'))
  console.log('[PASS] Four tabs, two refresh paths, activities, standalone PMS, logout, 9 assets + 4 translations')

  const controls = await context.newPage()
  for (const [route, api, heading] of [
    ['/dispatch', '/api/whitelist/floors', '大堂礼宾带路调度'],
    ['/programs', '/api/programs', '大堂与宴会厅演出编排']
  ]) {
    for (const refresh of [false, true]) {
      const loaded = controls.waitForResponse(base + api)
      if (refresh) await controls.reload()
      else await controls.goto(base + route)
      const response = await loaded
      assert.equal(response.status(), 200)
      assert.equal(response.request().method(), 'GET')
      await visible(controls.getByRole('heading', { name: heading, exact: true }))
      assert.equal(controls.url(), base + route)
    }
  }
  await controls.close()
  assert.deepEqual(failures, [])
  console.log('[PASS] Authenticated dispatch and program pages, protected reads and full reloads')

  const screen = await context.newPage()
  const stream = screen.waitForResponse(base + '/api/screen/stream')
  await screen.goto(base + '/screen', { waitUntil: 'domcontentloaded' })
  const response = await stream
  assert.match(response.headers()['content-type'], /text\/event-stream/)
  // Nginx consumes X-Accel-Buffering. Both paths must deliver the live event below.
  assert.equal(response.headers()['x-accel-buffering'], nginx ? undefined : 'no')
  await visible(screen.locator('.screen main h1'))
  await screen.getByText('正在连接', { exact: true }).waitFor({ state: 'hidden' })
  const eventId = 'offline-shared-ota'
  const notice = ws.waitForEvent('framereceived', ({ payload }) => {
    const frame = JSON.parse(payload)
    return frame.type === 'hub.event' && frame.event.event_id === eventId
  })
  const hook = await fetch(`http://127.0.0.1:${backend}/api/hub/events/ota-screen`, {
    method: 'POST', redirect: 'error', headers: { 'Content-Type': 'application/json', 'X-Hub-Token': token },
    body: JSON.stringify({ event_id: eventId, action: 'SHOW_OTA_QR', lang: 'en', duration_sec: 30 })
  })
  assert.equal(hook.status, 200)
  assert.equal((await hook.json()).event_id, eventId)
  await Promise.all([notice, visible(screen.getByText('How was your stay?', { exact: true }))])
  assert.ok(snapshots >= 2)
  assert.deepEqual(failures, [])
  console.log('[PASS] WSS snapshots + event ID, live SSE update, no failed or out-of-prefix browser responses')

  // Use the real summary over the two loopback hops, with no SDK or live microphone.
  const dashboard = await context.newPage()
  const audio = dashboard.getByRole('region', { name: '四语语音响应' })
  await dashboard.goto(base + '/')
  await visible(audio.getByText('暂无语音唤醒记录', { exact: true }))
  for (const [index, [lang, ms]] of [['zh', 2000], ['en', 1000], ['ja', null], ['ko', 2400]].entries()) {
    const reply = await fetch(`http://127.0.0.1:${backend}/api/hub/events/dialogue`, {
      method: 'POST', redirect: 'error', headers: { 'Content-Type': 'application/json', 'X-Hub-Token': token },
      body: JSON.stringify({ event_id: `offline-audio-${index}`, payload: {
        lang, trigger_type: 'wake_word', wakeup_to_first_audio_ms: ms,
        demand_category: 'other', route: 'faq', resolved: true
      } })
    })
    assert.equal(reply.status, 200)
    assert.equal((await reply.json()).deduplicated, false)
  }
  await dashboard.reload()
  await audio.getByRole('button', { name: '展开四语完整明细' }).click()
  const total = audio.getByRole('row').filter({ hasText: '总计' })
  await visible(total)
  assert.deepEqual(await total.locator('td').allTextContents(),
    ['3 / 4', '1', '75.00%', '1800.00 ms', '2400.00 ms', '2 轮', '66.67%', '50.00%'])
  assert.equal(await audio.locator('tbody tr').count(), 5)
  await dashboard.setViewportSize({ width: 390, height: 844 })
  await visible(audio.getByRole('rowheader', { name: '日语', exact: true }))
  assert.ok(await audio.evaluate(el => el.getBoundingClientRect().right <= window.innerWidth + 1))
  assert.deepEqual(failures, [])
  console.log('[PASS] Four-language wake-word panel, no-data state, P95, both rates, narrow viewport')
  await context.close()
}

async function main() {
  const browser = await chromium.launch({
    executablePath: process.env.HOTEL_CHROMIUM || undefined,
    args: [`--ignore-certificate-errors-spki-list=${pin}`, '--disable-background-networking',
      '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']
  })
  try {
    await exercise(browser)
  } finally {
    await browser.close()
  }
}

main().catch(error => {
  console.error(error.stack.replaceAll(staff, '[redacted]').replaceAll(manager, '[redacted]').replaceAll(token, '[redacted]'))
  process.exitCode = 1
})
