// 零依赖前端轻量 lint：
// 1) 所有 .js/.mjs 与 Vue SFC <script setup> 做语法检查（node --check，临时文件用完即删）；
// 2) 基础卫生：src 内禁止 debugger / console.log / eval(；
// 3) 基础可访问性/安全门禁：禁止 v-html、<img> 必须有 alt、关闭图标按钮必须有 aria-label、
//    弹层 .sheet 容器必须有 role="dialog" 与 aria-label。
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ROOT = path.resolve(__dirname, '..')
const SRC = path.join(ROOT, 'src')

function walk(dir, exts) {
  const files = []
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name === 'dist') continue
    const full = path.join(dir, name)
    const info = statSync(full)
    if (info.isDirectory()) files.push(...walk(full, exts))
    else if (exts.some((ext) => name.endsWith(ext))) files.push(full)
  }
  return files
}

function checkSyntax(file, source, tempDir) {
  const target = file.endsWith('.vue') ? path.join(tempDir, `${path.basename(file)}.mjs`) : file
  let input = source
  if (file.endsWith('.vue')) {
    const match = source.match(/<script setup>([\s\S]*?)<\/script>/)
    input = match ? match[1] || '' : ''
    writeFileSync(target, input, 'utf8')
  }
  const result = spawnSync(process.execPath, ['--check', target], {
    encoding: 'utf8',
    input: file.endsWith('.vue') ? undefined : undefined,
  })
  if (!result.stdout && !result.stderr && result.status === null) {
    // spawn failure
    return [`${file}: node --check 执行失败`]
  }
  if (result.status !== 0) {
    const msg = String(result.stderr || result.stdout || '').trim().split('\n').slice(0, 4).join(' | ')
    return [`${file}: 语法检查失败: ${msg}`]
  }
  return []
}

function main() {
  const tempDir = mkdtempSync(path.join(os.tmpdir(), 'ww-lint-'))
  const errors = []
  try {
    const codeFiles = [
      ...walk(SRC, ['.js', '.mjs', '.vue']),
      ...walk(path.join(ROOT, 'scripts'), ['.js', '.mjs']),
      ...walk(path.join(ROOT, 'tests'), ['.js', '.mjs']),
      ...walk(path.join(ROOT, 'public'), ['.js']),
    ]
    for (const file of codeFiles) {
      const source = readFileSync(file, 'utf8')
      errors.push(...checkSyntax(file, source, tempDir))
    }
    const srcFiles = walk(SRC, ['.js', '.mjs', '.vue'])
    for (const file of srcFiles) {
      const source = readFileSync(file, 'utf8')
      const lines = source.split('\n')
      lines.forEach((line, index) => {
        const trimmed = line.trim()
        if (trimmed.startsWith('//') || trimmed.startsWith('*')) return
        if (/\bdebugger\b/.test(trimmed)) errors.push(`${file}:${index + 1}: 禁止遗留 debugger`)
        if (/\bconsole\.log\s*\(/.test(trimmed)) errors.push(`${file}:${index + 1}: src 禁止 console.log`)
        if (/\beval\s*\(/.test(trimmed)) errors.push(`${file}:${index + 1}: 禁止使用 eval()`)
        if (file.endsWith('.vue')) {
          if (/\bv-html\b/.test(trimmed)) errors.push(`${file}:${index + 1}: 禁止使用 v-html（XSS 风险）`)
          if (/<img\b/i.test(trimmed) && !/\balt\s*=/.test(trimmed)) {
            errors.push(`${file}:${index + 1}: <img> 必须提供 alt 属性`)
          }
          if (/<button\b/i.test(trimmed) && /\bclass="[^"]*\bx\b/.test(trimmed) && !/\baria-label\s*=/.test(trimmed)) {
            errors.push(`${file}:${index + 1}: 关闭图标按钮必须有 aria-label`)
          }
          if (/<div\b[^>]*\bclass="[^"]*\bsheet\b(?![-\w])/.test(trimmed) && !/<div\b[^>]*\bsheet\b[^>]*\brole="dialog"/.test(trimmed)) {
            errors.push(`${file}:${index + 1}: 弹层 .sheet 容器必须有 role="dialog" 与 aria-label`)
          }
          if (/<div\b[^>]*\bclass="[^"]*\bsheet\b(?![-\w])/.test(trimmed) && !/\baria-label\s*=/.test(trimmed)) {
            errors.push(`${file}:${index + 1}: 弹层 .sheet 容器必须提供 aria-label`)
          }
        }
      })
    }
  } finally {
    rmSync(tempDir, { recursive: true, force: true })
  }
  if (errors.length) {
    console.error(`frontend lint failed (${errors.length} issues):`)
    for (const error of errors) console.error(`  - ${error}`)
    process.exit(1)
  }
  console.log('frontend lint OK')
}

main()
