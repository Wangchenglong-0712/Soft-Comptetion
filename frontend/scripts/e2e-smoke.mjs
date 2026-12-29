// 浏览器端到端冒烟（零新增依赖）：启动临时后端 + 无头 Chrome/Edge，通过原始 CDP 驱动真实页面。
// 用法（frontend/ 目录）：npm run e2e
// 可用环境变量：CHROME_PATH 指定浏览器；WINGWATCH_E2E_BASE_URL 复用已启动服务（需管理员口令 WINGWATCH_ADMIN_TOKEN）。
// 找不到 Chrome/Edge 时打印 SKIP 并以 0 退出，方便无浏览器 CI 环境。

import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, rmSync } from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ROOT = path.resolve(__dirname, '..', '..')
const ADMIN_TOKEN = process.env.WINGWATCH_ADMIN_TOKEN || 'wingwatch-admin'
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

function log(message) {
  console.log(`[e2e] ${message}`)
}

function findExecutable(candidates) {
  for (const candidate of candidates) {
    if (!candidate) continue
    if (path.isAbsolute(candidate)) {
      if (existsSync(candidate)) return candidate
    } else {
      return candidate
    }
  }
  return null
}

function findBrowser() {
  if (process.platform === 'win32') {
    return findExecutable([
      process.env.CHROME_PATH,
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
      'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    ])
  }
  if (process.platform === 'darwin') {
    return findExecutable([
      process.env.CHROME_PATH,
      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
      '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
      '/Applications/Chromium.app/Contents/MacOS/Chromium',
    ])
  }
  return findExecutable([
    process.env.CHROME_PATH,
    '/usr/bin/google-chrome',
    '/usr/bin/google-chrome-stable',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ])
}

function findPython() {
  const condaPython = process.env.CONDA_PREFIX
    ? path.join(process.env.CONDA_PREFIX, process.platform === 'win32' ? 'python.exe' : 'bin/python')
    : ''
  if (process.platform === 'win32') {
    return findExecutable([
      process.env.WINGWATCH_PYTHON,
      condaPython,
      'C:/miniconda3/envs/dasai/python.exe',
      'python',
    ])
  }
  return findExecutable([process.env.WINGWATCH_PYTHON, condaPython, 'python3', 'python'])
}

async function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.on('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address()
      server.close(() => resolve(port))
    })
  })
}

async function waitForHttp(url, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url)
      if (res.ok) return
    } catch {
      /* server not ready */
    }
    await sleep(250)
  }
  throw new Error(`HTTP not ready: ${url}`)
}

class CDP {
  constructor(wsUrl) {
    this.wsUrl = wsUrl
    this.nextId = 1
    this.pending = new Map()
    this.ws = null
  }

  async connect() {
    await new Promise((resolve, reject) => {
      const ws = new WebSocket(this.wsUrl)
      this.ws = ws
      ws.addEventListener('open', () => resolve())
      ws.addEventListener('error', () => reject(new Error('CDP WebSocket connection failed')))
      ws.addEventListener('message', (event) => {
        let message
        try {
          message = JSON.parse(typeof event.data === 'string' ? event.data : String(event.data))
        } catch {
          return
        }
        if (!message.id || !this.pending.has(message.id)) return
        const { resolve: resolvePending, reject: rejectPending } = this.pending.get(message.id)
        this.pending.delete(message.id)
        if (message.error) rejectPending(new Error(message.error.message || 'CDP error'))
        else resolvePending(message.result)
      })
    })
  }

  send(method, params = {}) {
    const id = this.nextId++
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }

  async evaluate(expression) {
    const result = await this.send('Runtime.evaluate', {
      expression,
      awaitPromise: true,
      returnByValue: true,
      userGesture: true,
    })
    if (result.exceptionDetails) {
      const detail = result.exceptionDetails.exception?.description || result.exceptionDetails.text
      throw new Error(`CDP evaluate exception: ${detail}`)
    }
    return result.result?.value
  }

  async navigate(url) {
    await this.send('Page.enable')
    await this.send('Runtime.enable')
    await this.send('Page.navigate', { url })
    await sleep(350)
  }

  async waitFor(expression, { timeout = 15000, label = expression } = {}) {
    const deadline = Date.now() + timeout
    while (Date.now() < deadline) {
      try {
        const ok = await this.evaluate(
          `(() => { try { return Boolean(${expression}) } catch (e) { return false } })()`
        )
        if (ok) return
      } catch {
        /* navigation / execution context may be swapping */
      }
      await sleep(150)
    }
    throw new Error(`E2E timeout waiting for: ${label}`)
  }

  async clickText(text, selector = 'button, a') {
    const ok = await this.evaluate(
      `(() => {
        const target = ${JSON.stringify(text)};
        const els = [...document.querySelectorAll(${JSON.stringify(selector)})];
        const el = els.find((item) => (item.innerText || item.textContent || '').trim().includes(target) && !item.disabled);
        if (!el) return false;
        el.click();
        return true;
      })()`
    )
    if (!ok) throw new Error(`E2E click target not found: ${text}`)
  }

  async setInput(selector, value) {
    const ok = await this.evaluate(
      `(() => {
        const el = document.querySelector(${JSON.stringify(selector)});
        if (!el) return false;
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(el, ${JSON.stringify(value)});
        el.dispatchEvent(new Event('input', { bubbles: true }));
        return true;
      })()`
    )
    if (!ok) throw new Error(`E2E input not found: ${selector}`)
  }

  close() {
    try {
      this.ws?.close()
    } catch {
      /* ignore */
    }
  }
}

async function main() {
  const browserPath = findBrowser()
  if (!browserPath) {
    if (process.env.WINGWATCH_E2E_REQUIRE_BROWSER === '1') {
      throw new Error('no Chrome/Edge found (CHROME_PATH required when WINGWATCH_E2E_REQUIRE_BROWSER=1)')
    }
    log('SKIP: no Chrome/Edge found (set CHROME_PATH to enable browser E2E)')
    return
  }
  const tempDir = mkdtempSync(path.join(os.tmpdir(), 'ww-e2e-'))
  const profileDir = path.join(tempDir, 'profile')
  const dbPath = path.join(tempDir, 'e2e.db').replace(/\\/g, '/')
  let serverProc = null
  let browserProc = null
  let cdp = null
  try {
    let baseUrl = (process.env.WINGWATCH_E2E_BASE_URL || '').replace(/\/$/, '')
    if (!baseUrl) {
      const python = findPython()
      if (!python) {
        log('SKIP: python not found (set WINGWATCH_PYTHON or WINGWATCH_E2E_BASE_URL)')
        return
      }
      const port = await freePort()
      baseUrl = `http://127.0.0.1:${port}`
      const env = {
        ...process.env,
        DATABASE_URL: `sqlite:///${dbPath}`,
        REAL_FLIGHT_ENABLED: 'false',
        BACKGROUND_SWEEPER_ENABLED: 'false',
        ADMIN_TOKEN,
        DEEPSEEK_API_KEY: '',
        GAODE_API_KEY: '',
        NOTIFY_WEBHOOK_URL: '',
        FEISHU_APP_ID: '',
        FEISHU_APP_SECRET: '',
        FEISHU_VERIFICATION_TOKEN: '',
      }
      serverProc = spawn(
        python,
        ['-X', 'utf8', '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)],
        { cwd: path.join(ROOT, 'backend'), env, stdio: ['ignore', 'pipe', 'pipe'] }
      )
      let serverLog = ''
      serverProc.stdout.on('data', (chunk) => (serverLog += chunk.toString()))
      serverProc.stderr.on('data', (chunk) => (serverLog += chunk.toString()))
      try {
        await waitForHttp(`${baseUrl}/health`, 30000)
      } catch (error) {
        throw new Error(`backend not ready: ${error.message}\n${serverLog.slice(-1500)}`)
      }
      log(`temporary backend ready at ${baseUrl}`)
    }

    // 创建一个真实用户委托，供管理员看板列表/详情用例使用
    const fixtureRegRes = await fetch(`${baseUrl}/api/users/register`, { method: 'POST' })
    if (!fixtureRegRes.ok) throw new Error(`fixture user register failed: HTTP ${fixtureRegRes.status}`)
    const fixtureUser = await fixtureRegRes.json()
    const fixtureOrderRes = await fetch(`${baseUrl}/api/orders`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-User-Id': fixtureUser.user_id,
        'X-User-Secret': fixtureUser.user_secret,
      },
      body: JSON.stringify({
        user_id: fixtureUser.user_id,
        target: '看板验收-福州-成都',
        category: 'flight',
        conditions: { route: '福州-成都', date: '2027-02-14', live_only: 'true' },
        quantity: 1,
        budget_max: 900,
        raw_text: '看板验收',
      }),
    })
    if (!fixtureOrderRes.ok) throw new Error(`fixture order create failed: HTTP ${fixtureOrderRes.status}`)
    await fetch(`${baseUrl}/api/orders/${(await fixtureOrderRes.json()).order.id}/activate`, {
      method: 'POST',
      headers: {
        'X-User-Id': fixtureUser.user_id,
        'X-User-Secret': fixtureUser.user_secret,
      },
    })
    log('real order fixture ready')

    const cdpPort = await freePort()
    browserProc = spawn(
      browserPath,
      [
        '--headless=new',
        '--disable-gpu',
        '--no-sandbox',
        '--no-first-run',
        '--no-default-browser-check',
        '--remote-allow-origins=*',
        `--remote-debugging-port=${cdpPort}`,
        `--user-data-dir=${profileDir}`,
        '--window-size=1280,900',
        'about:blank',
      ],
      { stdio: 'ignore' }
    )
    await waitForHttp(`http://127.0.0.1:${cdpPort}/json/version`, 15000)
    let target = null
    for (let i = 0; i < 40 && !target; i += 1) {
      try {
        const targets = await (await fetch(`http://127.0.0.1:${cdpPort}/json/list`)).json()
        target = targets.find((item) => item.type === 'page' && item.webSocketDebuggerUrl)
      } catch {
        /* retry */
      }
      if (!target) await sleep(150)
    }
    if (!target) {
      const created = await (
        await fetch(`http://127.0.0.1:${cdpPort}/json/new?about:blank`, { method: 'PUT' })
      ).json()
      target = created
    }
    cdp = new CDP(target.webSocketDebuggerUrl)
    await cdp.connect()
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')

    // 1) 管理员端登录 → 任务详情 → 搜索过滤 → 通知队列
    await cdp.navigate(`${baseUrl}/admin`)
    await cdp.waitFor(`document.querySelector('#admin-token') !== null`, { label: 'admin login input' })
    await cdp.setInput('#admin-token', ADMIN_TOKEN)
    await cdp.clickText('进入管理员端')
    await cdp.waitFor(
      `document.body.innerText.includes('蹲守任务') && document.querySelectorAll('.o-item').length > 0`,
      { timeout: 15000, label: 'admin task list' }
    )
    log('admin login + task list OK')
    await cdp.waitFor(
      `!document.body.innerText.includes('演示工具') && !document.body.innerText.includes('预置示例')`,
      { timeout: 5000, label: 'admin demo tools removed' }
    )
    await cdp.clickText('详情', '.o-item button')
    await cdp.waitFor(
      `document.body.innerText.includes('执行记录') && document.body.innerText.includes('蹲守条件')`,
      { label: 'admin order detail' }
    )
    log('admin order detail OK')
    await cdp.setInput('[data-testid="order-search"]', '不存在的关键字xyz')
    await cdp.waitFor(`document.body.innerText.includes('没有匹配当前搜索/状态的任务')`, {
      timeout: 5000,
      label: 'admin search filter',
    })
    await cdp.setInput('[data-testid="order-search"]', '')
    log('admin search filter OK')
    await cdp.clickText('通知队列')
    await cdp.waitFor(`document.body.innerText.includes('外部通知')`, {
      timeout: 5000,
      label: 'admin outbox panel',
    })
    log('admin outbox panel OK')
    const adminSessionToken = await cdp.evaluate(
      `sessionStorage.getItem('ww_admin_token') || localStorage.getItem('ww_admin_token') || ''`
    )
    if (!adminSessionToken) throw new Error('admin session token missing after login')
    await cdp.clickText('退出管理')
    await cdp.waitFor(`document.querySelector('#admin-token') !== null`, {
      timeout: 8000,
      label: 'admin logged out',
    })
    const revokedCheck = await fetch(`${baseUrl}/api/orders`, {
      headers: { 'X-Admin-Token': adminSessionToken },
    })
    if (revokedCheck.status !== 401) {
      throw new Error(`revoked admin session token should be 401, got ${revokedCheck.status}`)
    }
    log('admin logout revokes session token server-side OK')

    // 2) 用户端：生成设备迁移码 → 模拟新设备清缓存 → 凭迁移码恢复同一身份与委托
    await cdp.navigate(`${baseUrl}/u`)
    await cdp.waitFor(
      `document.querySelector('[data-testid="open-data-sheet"]') !== null && document.body.innerText.includes('正在帮你盯')`,
      { timeout: 15000, label: 'user page ready' }
    )
    const creds = await cdp.evaluate(
      `(() => ({ uid: localStorage.getItem('ww_uid'), secret: localStorage.getItem('ww_secret') }))()`
    )
    if (!creds.uid || !creds.secret) throw new Error('user page did not register anonymous identity')
    const createRes = await fetch(`${baseUrl}/api/orders`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-User-Id': creds.uid,
        'X-User-Secret': creds.secret,
      },
      body: JSON.stringify({
        user_id: creds.uid,
        target: '迁移测试-福州-成都',
        category: 'flight',
        conditions: { route: '福州-成都', date: '2027-02-14', live_only: 'true' },
        quantity: 1,
        budget_max: 900,
        raw_text: '迁移测试',
      }),
    })
    if (!createRes.ok) throw new Error(`create order failed: HTTP ${createRes.status}`)
    const browserOrderId = (await createRes.json()).order.id
    log('user page identity registered + order created')

    await cdp.evaluate(`document.querySelector('[data-testid="open-data-sheet"]').click()`)
    await cdp.waitFor(`document.querySelector('[data-testid="transfer-generate-btn"]') !== null`, {
      label: 'data sheet opened',
    })
    await cdp.evaluate(`document.querySelector('[data-testid="transfer-generate-btn"]').click()`)
    await cdp.waitFor(
      `(() => { const el = document.querySelector('[data-testid="transfer-code"] b'); return el && /^[A-Z0-9]{6}$/.test(el.innerText.trim()) })()`,
      { label: 'transfer code generated' }
    )
    const transferCode = await cdp.evaluate(
      `document.querySelector('[data-testid="transfer-code"] b').innerText.trim()`
    )
    log(`transfer code generated: ${transferCode}`)

    // 模拟另一台设备：清空 localStorage 后重新打开用户端（自动注册全新匿名身份）
    await cdp.evaluate(`localStorage.removeItem('ww_uid'); localStorage.removeItem('ww_secret'); true`)
    await cdp.navigate(`${baseUrl}/u`)
    await cdp.waitFor(
      `document.querySelector('[data-testid="open-data-sheet"]') !== null && document.body.innerText.includes('正在帮你盯')`,
      { timeout: 15000, label: 'new device user page ready' }
    )
    const newUid = await cdp.evaluate(`localStorage.getItem('ww_uid')`)
    if (!newUid || newUid === creds.uid) throw new Error('new device should start with a different identity')

    await cdp.evaluate(`document.querySelector('[data-testid="open-data-sheet"]').click()`)
    await cdp.waitFor(`document.querySelector('[data-testid="transfer-claim-input"]') !== null`, {
      label: 'transfer claim input',
    })
    await cdp.setInput('[data-testid="transfer-claim-input"]', transferCode)
    await cdp.evaluate(`document.querySelector('[data-testid="transfer-claim-btn"]').click()`)
    await cdp.waitFor(`localStorage.getItem('ww_uid') === ${JSON.stringify(creds.uid)}`, {
      timeout: 10000,
      label: 'identity migrated to original user',
    })
    await cdp.waitFor(`document.body.innerText.includes('迁移测试-福州-成都')`, {
      timeout: 10000,
      label: 'migrated order visible on new device',
    })
    log('multi-device identity migration + order visibility OK')

    // 3) AI 智能体弹层：本地规划器调用 list_orders → 展示回复与执行轨迹
    const agentHintBefore = await cdp.evaluate(
      `(() => { const b = document.querySelector('[data-testid="open-agent-sheet"]'); return b ? { hasHint: b.classList.contains('has-hint'), seen: localStorage.getItem('ww_agent_entry_seen_v1') } : null })()`
    )
    if (!agentHintBefore || !agentHintBefore.hasHint || agentHintBefore.seen === '1') {
      throw new Error('agent entry hint should be visible before first open')
    }
    await cdp.evaluate(`document.querySelector('[data-testid="open-agent-sheet"]').click()`)
    await cdp.waitFor(
      `(() => { const b = document.querySelector('[data-testid="open-agent-sheet"]'); return Boolean(b) && !b.classList.contains('has-hint') && localStorage.getItem('ww_agent_entry_seen_v1') === '1' })()`,
      { label: 'agent entry hint dismissed and remembered' }
    )
    await cdp.waitFor(`document.querySelector('[data-testid="agent-input"]') !== null`, {
      label: 'agent sheet opened',
    })
    await cdp.evaluate(`(() => {
      const el = document.querySelector('[data-testid="agent-input"]');
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      setter.call(el, '我的委托');
      el.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    })()`)
    await cdp.evaluate(`document.querySelector('[data-testid="agent-send"]').click()`)
    await cdp.waitFor(
      `(() => { const log = document.querySelector('[data-testid="agent-log"]'); return log && log.innerText.includes('你当前的委托') && log.innerText.includes('迁移测试-福州-成都') && log.innerText.includes('执行轨迹') })()`,
      { timeout: 12000, label: 'agent reply rendered' }
    )
    log('AI agent sheet local planner roundtrip OK')

    // 4) 手机视口：真实用户端（/demo 已移除，旧链接回退 /u）→ Pareto 备选 → 仅本地 AI → 恢复码轮换
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 390,
      height: 844,
      deviceScaleFactor: 2,
      mobile: true,
    })
    await cdp.navigate(`${baseUrl}/demo`)
    await cdp.waitFor(
      `location.pathname === '/u' && document.querySelector('[data-testid="demo-banner"]') === null && !localStorage.getItem('ww_demo_uid') && document.body.innerText.includes('迁移测试-福州-成都')`,
      { timeout: 15000, label: 'mobile real user page + legacy /demo redirect' }
    )
    log('mobile real-only user page + legacy /demo redirect OK')

    // 系统通知深链：/u?order=... 打开后自动定位并高亮对应委托
    await cdp.navigate(`${baseUrl}/u?order=${browserOrderId}`)
    await cdp.waitFor(
      `location.pathname === '/u' && !location.search && document.querySelector('[data-order-id="${browserOrderId}"]') !== null && document.querySelector('.deep-link-focus') !== null`,
      { timeout: 15000, label: 'notification deep link focuses order' }
    )
    log('notification deep link focus OK')

    await cdp.evaluate(`(() => { const d = document.querySelector('[data-testid="order-more-tools"]'); if (d) d.open = true; return true })()`)
    await cdp.clickText('Pareto 备选', '.o-more button')
    await cdp.waitFor(
      `document.body.innerText.includes('Pareto 前沿') && document.body.innerText.includes('邻近日期价差')`,
      { timeout: 8000, label: 'Pareto alternatives sheet' }
    )
    await cdp.clickText('关闭', '.sheet-actions button')
    log('mobile Pareto alternatives sheet OK')

    await cdp.evaluate(`document.querySelector('[data-testid="open-data-sheet"]').click()`)
    await cdp.waitFor(
      `(() => { const el = document.querySelector('[data-testid="ai-policy-toggle"] input'); return Boolean(el) && !el.disabled })()`,
      { label: 'AI policy toggle loaded' }
    )
    await cdp.evaluate(`document.querySelector('[data-testid="ai-policy-toggle"] input').click()`)
    await cdp.waitFor(
      `document.body.innerText.includes('仅本地 AI（不上传云端模型）')`,
      { timeout: 8000, label: 'local-only AI policy saved' }
    )
    // 等待成绩单：打开「我的数据」时加载汇总（无快照/未付款不参与节省统计）
    await cdp.waitFor(
      `(() => {
        const el = document.querySelector('[data-testid="wait-recap-block"]')
        return Boolean(el) && Boolean(document.querySelector('[data-testid="wait-recap-refresh-btn"]')) && el.innerText.includes('委托总数')
      })()`,
      { timeout: 8000, label: 'wait recap summary loaded' }
    )
    // Web Push 系统通知入口（安全上下文/浏览器能力检测由页面提示）
    await cdp.waitFor(`document.querySelector('[data-testid="push-notify-block"]') !== null`, {
      timeout: 5000,
      label: 'web push block rendered',
    })
    // AI 行为账本入口（用户可见每次 AI 调用用途/模式/摘要）
    await cdp.waitFor(
      `document.querySelector('[data-testid="ai-ledger"]') !== null && document.querySelector('[data-testid="ai-ledger-refresh"]') !== null`,
      { timeout: 5000, label: 'AI ledger rendered' }
    )
    // 重新生成恢复码：旧恢复码/迁移设备令牌立即失效，本地凭证同步更新
    const oldUserSecret = await cdp.evaluate(`localStorage.getItem('ww_secret')`)
    await cdp.evaluate(`window.confirm = () => true; true`)
    await cdp.evaluate(`document.querySelector('[data-testid="rotate-recovery-btn"]').click()`)
    await cdp.waitFor(
      `(() => { const s = localStorage.getItem('ww_secret'); return Boolean(s) && s !== ${JSON.stringify(oldUserSecret)} })()`,
      { timeout: 10000, label: 'recovery code rotated and stored' }
    )
    await cdp.evaluate(`document.querySelector('.sheet-head .x').click(); true`)
    log('mobile local-only AI toggle + Web Push block + recovery-code rotation OK')

    // 5) PWA 离线壳 + 离线只读快照：断网重载仍显示缓存委托与离线提示，恢复网络后自动刷新
    const swReady = await cdp.evaluate(
      `(async () => {
        if (!('serviceWorker' in navigator)) return false
        const reg = await navigator.serviceWorker.ready
        const cache = await caches.open('ww-shell-4.12')
        return Boolean(reg.active) && Boolean(await cache.match('/u'))
      })()`
    )
    if (!swReady) throw new Error('service worker shell cache not ready')
    await cdp.waitFor(`Boolean(localStorage.getItem('ww_offline_snapshot_v1'))`, {
      timeout: 5000,
      label: 'offline snapshot persisted',
    })
    await cdp.send('Network.enable')
    await cdp.send('Network.emulateNetworkConditions', {
      offline: true,
      latency: 0,
      downloadThroughput: 0,
      uploadThroughput: 0,
    })
    await cdp.send('Page.reload', { ignoreCache: false })
    await cdp.waitFor(
      `document.querySelector('[data-testid="offline-bar"]') !== null && document.body.innerText.includes('迁移测试-福州-成都')`,
      { timeout: 15000, label: 'offline shell + cached orders rendered' }
    )
    log('PWA offline shell + cached snapshot OK')
    await cdp.send('Network.emulateNetworkConditions', {
      offline: false,
      latency: 0,
      downloadThroughput: -1,
      uploadThroughput: -1,
    })
    await cdp.evaluate(`window.dispatchEvent(new Event('online')); true`)
    await cdp.waitFor(
      `document.querySelector('[data-testid="offline-bar"]') === null && document.body.innerText.includes('迁移测试-福州-成都')`,
      { timeout: 15000, label: 'online refresh clears offline state' }
    )
    log('PWA online recovery OK')
    log('E2E PASS')
  } finally {
    cdp?.close()
    try {
      browserProc?.kill()
    } catch {
      /* ignore */
    }
    try {
      serverProc?.kill()
    } catch {
      /* ignore */
    }
    await sleep(300)
    try {
      rmSync(tempDir, { recursive: true, force: true })
    } catch {
      /* ignore */
    }
  }
}

main().catch((error) => {
  console.error(`[e2e] FAIL: ${error.message}`)
  process.exit(1)
})
