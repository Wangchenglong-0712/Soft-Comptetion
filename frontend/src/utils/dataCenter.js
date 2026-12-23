// 「我的数据」纯函数：恢复码编解码、webcal 链接构建、通知通道自检结果摘要。
// 从 UserView 抽离，便于 Node 单测覆盖并降低大组件复杂度。

export function encodeRecoveryCode(creds) {
  return 'WW1:' + btoa(JSON.stringify({ u: creds.userId, s: creds.userSecret }))
}

export function decodeRecoveryCode(raw) {
  const text = String(raw || '').trim()
  if (!text.startsWith('WW1:')) throw new Error('恢复码格式不正确（应以 WW1: 开头）')
  let data
  try {
    data = JSON.parse(atob(text.slice(4)))
  } catch {
    throw new Error('恢复码内容损坏或不是合法编码')
  }
  const userId = String((data && data.u) || '').trim()
  const userSecret = String((data && data.s) || '').trim()
  if (!userId || !userSecret) throw new Error('恢复码缺少身份信息')
  return { userId, userSecret }
}

export function buildWebcalUrl(path, locationHref) {
  const raw = String(path || '').trim()
  if (!raw) return ''
  const base = locationHref || 'http://localhost/'
  return new URL(raw, base).href.replace(/^https?:/, 'webcal:')
}

export function summarizeNotifyTest(result) {
  const data = result || {}
  if (!data.channel_count) {
    return { kind: 'empty', message: data.hint || '尚未配置外部通知通道' }
  }
  const results = Array.isArray(data.results) ? data.results : []
  const okCount = results.filter((item) => item && item.ok).length
  if (data.any_ok) {
    return {
      kind: 'ok',
      message: `测试通知已发送：${okCount} 个通道成功${okCount < data.channel_count ? '，部分通道失败' : ''}`,
    }
  }
  return { kind: 'fail', message: '测试通知全部失败，请查看各通道错误提示' }
}
