// 核心组件 SSR 渲染测试（零新增依赖：使用 Vue 自带的 @vue/compiler-sfc 与 vue/server-renderer）。
// 覆盖：StatusBadge 状态文案、DecisionCardItem 决策卡核心信息、UserDataSheet 数据主权/Web Push/可访问性属性。
import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { compileScript, parse } from '@vue/compiler-sfc'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const COMPONENTS_DIR = path.resolve(__dirname, '..', 'src', 'components')
const tempDir = mkdtempSync(path.join(__dirname, '.sfc-render-'))

async function loadComponent(relativeFile) {
  const filename = path.join(COMPONENTS_DIR, relativeFile)
  const source = readFileSync(filename, 'utf8')
  const { descriptor, errors } = parse(source, { filename })
  if (errors.length) throw new Error(`SFC parse error: ${errors[0].message}`)
  const id = relativeFile.replace(/[^a-zA-Z0-9]/g, '_')
  const compiled = compileScript(descriptor, { id, inlineTemplate: true })
  const target = path.join(tempDir, `${id}.mjs`)
  writeFileSync(target, compiled.content, 'utf8')
  const module = await import(pathToFileURL(target).href)
  return module.default
}

async function renderComponent(relativeFile, props = {}) {
  const component = await loadComponent(relativeFile)
  return renderToString(createSSRApp(component, props))
}

test.after(() => {
  rmSync(tempDir, { recursive: true, force: true })
})

test('StatusBadge renders readable labels for key statuses', async () => {
  const watching = await renderComponent('StatusBadge.vue', { status: 'watching' })
  assert.match(watching, /盯着中/)
  assert.match(watching, /badge blue/)
  const awaiting = await renderComponent('StatusBadge.vue', { status: 'awaiting_payment' })
  assert.match(awaiting, /待付款/)
  const paid = await renderComponent('StatusBadge.vue', { status: 'payment_confirmed' })
  assert.match(paid, /已付款/)
  const unknown = await renderComponent('StatusBadge.vue', { status: 'custom_state' })
  assert.match(unknown, /custom_state/)
})

test('DecisionCardItem renders price breakdown, reasons and confirm controls', async () => {
  const html = await renderComponent('DecisionCardItem.vue', {
    card: {
      id: 1,
      title: '福州-成都：降价出现！',
      price: 780,
      quantity: 2,
      ticket_price: 600,
      airport_fee: 50,
      fuel_surcharge: 130,
      source_note: '飞猪实时价 · 21:10',
      order_target: '福州-成都',
      fare_source: 'local_rule',
      reasons: ['低于预算 ¥800', '晚班直飞'],
      status: 'pending',
      remaining_seconds: 120,
    },
  })
  assert.match(html, /福州-成都：降价出现/)
  assert.match(html, /780/)
  assert.match(html, /共 ¥1560/)
  assert.match(html, /含税估算/)
  assert.match(html, /低于预算/)
  assert.match(html, /同意购买/)
  assert.match(html, /不要了/)
})

test('UserDataSheet renders accessible dialog, Web Push block, recovery rotation and AI policy', async () => {
  const html = await renderComponent('UserDataSheet.vue', {
    aiPolicy: { cloud_ai_enabled: true },
    pushStatus: {
      enabled: true,
      public_key: 'test-key',
      subscriptions: [{ id: 1, endpoint: 'https://push.example.com/sub/1' }],
    },
  })
  assert.match(html, /role="dialog"/)
  assert.match(html, /aria-modal="true"/)
  assert.match(html, /aria-label="我的数据"/)
  assert.match(html, /aria-label="关闭"/)
  assert.match(html, /系统通知（Web Push/)
  assert.match(html, /当前已订阅 1 台设备/)
  assert.match(html, /开启本机系统通知/)
  assert.match(html, /关闭本机通知/)
  assert.match(html, /重新生成恢复码/)
  assert.match(html, /仅本地 AI/)
  assert.match(html, /删除我的全部数据/)
})
