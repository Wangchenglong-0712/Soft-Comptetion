// 等待成绩单展示辅助（纯函数，便于 Node 单测）：时长/状态/节省金额/单行摘要格式化。

export function formatWaitHours(hours) {
  const value = Number(hours || 0)
  if (!Number.isFinite(value) || value <= 0) return '0 小时'
  if (value < 1) return '不到 1 小时'
  if (value < 24) return `${Math.round(value)} 小时`
  const days = Math.floor(value / 24)
  const rem = Math.round(value - days * 24)
  return rem > 0 ? `${days} 天 ${rem} 小时` : `${days} 天`
}

export function waitRecapStatusLabel(status) {
  return (
    {
      draft: '草稿',
      watching: '蹲守中',
      triggered: '待确认',
      executing: '执行中',
      awaiting_payment: '待付款',
      executed: '已订好',
      expired: '已过期',
      cancelled: '已取消',
    }[status] ||
    status ||
    '未知'
  )
}

export function formatSavedAmount(saved) {
  if (saved === null || saved === undefined || saved === '') return '—'
  const value = Number(saved)
  if (!Number.isFinite(value)) return '—'
  if (value > 0) return `省 ¥${value}`
  if (value < 0) return `多付 ¥${Math.abs(value)}`
  return '与首次观察价持平'
}

export function formatRecapPercent(rate) {
  const value = Number(rate || 0)
  if (!Number.isFinite(value)) return '0%'
  return `${Math.round(value * 100)}%`
}

export function formatRecapItem(item) {
  if (!item || typeof item !== 'object') return ''
  const parts = []
  if (item.activated_at_local) parts.push(`${item.activated_at_local} 起`)
  parts.push(`守候 ${formatWaitHours(item.wait_hours)}`)
  parts.push(`巡检 ${Number(item.polls || 0)} 轮`)
  const cards = item.cards || {}
  if (Number(cards.total || 0) > 0) {
    parts.push(
      `决策卡 ${Number(cards.confirmed || 0)} 确认 / ${Number(cards.rejected || 0)} 拒绝 / ${Number(cards.expired || 0)} 过期`,
    )
  }
  if (Number(item.paid_total || 0) > 0) {
    parts.push(`实付 ¥${item.paid_total}（${Number(item.paid_quantity || 0)} 张）`)
  }
  if (item.reference_price !== null && item.reference_price !== undefined) {
    parts.push(`首次观察价 ¥${item.reference_price}`)
  }
  if (item.saved_amount !== null && item.saved_amount !== undefined) {
    parts.push(formatSavedAmount(item.saved_amount))
  }
  return parts.join(' · ')
}
