// 用户端 AI 主理值守 composable：守候简报 / AI 站会 / 购买顾问 / 策略师 / AI 值守室（周复盘 + 可逆小代办 + 值守日志）。
// 从 UserView.vue 拆出，保持模板绑定名称不变，降低页面脚本复杂度并便于 Node 单测覆盖。

import { ref } from 'vue'
import { api } from '../api.js'

export function useUserAiDirector({
  showToast,
  refresh,
  createError,
  cards,
  offlineMode,
  persistOfflineSnapshot,
}) {
  const dailyBrief = ref(null)
  const dailyBriefBusy = ref(false)
  // AI 主理值守：每日站会 / 购买顾问 / 策略师 / AI 值守室（周复盘+可逆小代办+值守日志）
  const standup = ref(null)
  const standupReplyBusy = ref(false)
  const standupReplyResult = ref(null)
  const standupError = ref('')
  const adviceByCard = ref({})
  const adviceRequested = new Set()
  const adviceLoading = ref(null)
  const strategyOrder = ref(null)
  const strategyPlan = ref(null)
  const strategyLoading = ref(false)
  const strategyError = ref('')
  const strategyBusyId = ref('')
  const aiHubOpen = ref(false)
  const weeklyReview = ref(null)
  const aiActionsList = ref([])
  const aiLogs = ref([])
  const aiHubLoading = ref(false)
  const aiHubBusyId = ref('')
  const aiHubError = ref('')

  /* ---------- AI 主动守候简报 ---------- */

  async function loadStandup({ generate = false } = {}) {
    try {
      const res = await api.aiStandup(generate)
      standup.value = res || null
      dailyBrief.value = (res && res.brief) || null
      standupError.value = ''
    } catch {
      /* 站会为增强能力：失败保留旧值，不阻塞主流程 */
    }
  }

  async function loadDailyBrief() {
    // AI 主入口：每天首次打开自动生成/刷新当日站会简报（后端仅在缺失或非今日时触发生成）
    await loadStandup({ generate: true })
    if (!offlineMode.value) persistOfflineSnapshot()
  }

  async function generateDailyBrief() {
    if (dailyBriefBusy.value) return
    dailyBriefBusy.value = true
    try {
      const res = await api.generateDailyBrief()
      dailyBrief.value = (res && res.brief) || null
      await loadStandup({ generate: false })
      if (res && res.brief) showToast('已生成今日守候简报')
      else showToast((res && res.message) || '当前没有进行中的委托')
    } catch (e) {
      showToast(e.message || '生成守候简报失败')
    } finally {
      dailyBriefBusy.value = false
    }
  }

  async function loadPendingAdvice(list) {
    const pending = (list || cards.value || []).filter((c) => c.status === 'pending')
    for (const c of pending) {
      const key = String(c.id)
      if (adviceRequested.has(key)) continue
      adviceRequested.add(key)
      adviceLoading.value = c.id
      try {
        const res = await api.orderPurchaseAdvice(c.order_id, c.id)
        if (res && res.advice) {
          adviceByCard.value = { ...adviceByCard.value, [key]: res.advice }
        }
      } catch {
        adviceRequested.delete(key)
      } finally {
        if (adviceLoading.value === c.id) adviceLoading.value = null
      }
    }
  }

  async function submitStandupReply(text) {
    const clean = String(text || '').trim()
    if (!clean || standupReplyBusy.value) return
    standupReplyBusy.value = true
    standupError.value = ''
    try {
      const res = await api.standupReply(clean)
      standupReplyResult.value = res.result || null
      await loadStandup({ generate: false })
    } catch (e) {
      standupError.value = e.message || '站会回复失败'
    } finally {
      standupReplyBusy.value = false
    }
  }

  async function confirmAgentProposal({ sessionId, proposalId }) {
    try {
      const res = await api.agentConfirmProposal(sessionId, proposalId)
      showToast(res.summary || '已确认执行')
      await loadStandup({ generate: false })
      await refresh()
    } catch (e) {
      showToast(e.message || '确认方案失败')
    }
  }

  async function rejectAgentProposal({ sessionId, proposalId }) {
    try {
      const res = await api.agentRejectProposal(sessionId, proposalId)
      showToast(res.summary || '已忽略该方案')
      await loadStandup({ generate: false })
    } catch (e) {
      showToast(e.message || '忽略方案失败')
    }
  }

  async function acceptStrategyProposalFlow(orderId, proposalId) {
    createError.value = ''
    try {
      const res = await api.acceptStrategyProposal(orderId, proposalId)
      showToast(`已按建议改单（${Object.keys(res.changes || {}).length} 项变更）`)
      await loadStandup({ generate: false })
      if (strategyOrder.value && strategyOrder.value.id === orderId) await loadStrategyPlan()
      await refresh()
    } catch (e) {
      showToast(e.message || '采纳策略建议失败')
    }
  }

  async function rejectStrategyProposalFlow(orderId, proposalId) {
    try {
      await api.rejectStrategyProposal(orderId, proposalId)
      showToast('已忽略该策略建议，委托条件未改动')
      await loadStandup({ generate: false })
      if (strategyOrder.value && strategyOrder.value.id === orderId) await loadStrategyPlan()
    } catch (e) {
      showToast(e.message || '忽略策略建议失败')
    }
  }

  function acceptStrategyFromStandup(proposal) {
    if (!proposal) return
    return acceptStrategyProposalFlow(proposal.order_id, proposal.id)
  }

  function rejectStrategyFromStandup(proposal) {
    if (!proposal) return
    return rejectStrategyProposalFlow(proposal.order_id, proposal.id)
  }

  async function loadStrategyPlan() {
    if (!strategyOrder.value) return
    strategyLoading.value = true
    strategyError.value = ''
    try {
      const res = await api.orderStrategyPlan(strategyOrder.value.id)
      strategyPlan.value = res.plan || null
    } catch (e) {
      strategyError.value = e.message || 'AI 策略加载失败'
    } finally {
      strategyLoading.value = false
    }
  }

  async function openStrategy(order) {
    strategyOrder.value = order
    strategyPlan.value = null
    strategyError.value = ''
    await loadStrategyPlan()
  }

  async function applyStrategyOption(option) {
    const order = strategyOrder.value
    if (!order || !option || strategyBusyId.value) return
    if (typeof window !== 'undefined' && !window.confirm(`确定采纳「${option.title}」并更新委托条件吗？`)) return
    strategyBusyId.value = `option:${option.id}`
    try {
      const res = await api.applyStrategyOption(order.id, option.id)
      showToast(`已按策略放宽改单（${Object.keys(res.changes || {}).length} 项变更）`)
      await loadStrategyPlan()
      await loadStandup({ generate: false })
      await refresh()
    } catch (e) {
      strategyError.value = e.message || '应用策略放宽失败'
    } finally {
      strategyBusyId.value = ''
    }
  }

  async function acceptProposalFromSheet(proposal) {
    if (!proposal || !strategyOrder.value) return
    strategyBusyId.value = `proposal:${proposal.id}`
    try {
      await acceptStrategyProposalFlow(strategyOrder.value.id, proposal.id)
    } finally {
      strategyBusyId.value = ''
    }
  }

  async function rejectProposalFromSheet(proposal) {
    if (!proposal || !strategyOrder.value) return
    strategyBusyId.value = `proposal:${proposal.id}`
    try {
      await rejectStrategyProposalFlow(strategyOrder.value.id, proposal.id)
    } finally {
      strategyBusyId.value = ''
    }
  }

  async function toggleAutonomy(order) {
    if (!order) return
    const next = order.ai_autonomy === 'assist' ? 'advise' : 'assist'
    if (typeof window !== 'undefined') {
      const tip = next === 'assist'
        ? '开启「助手代办」后，AI 可自动生成值守计划、整理比价摘要、写搭子消息草稿、付款后补充清单项（均可撤销）；改单和付款仍需你确认。确定开启吗？'
        : '关闭后 AI 只提醒与建议，不再自动做可逆小事。确定关闭吗？'
      if (!window.confirm(tip)) return
    }
    try {
      await api.updateOrderAutonomy(order.id, next)
      showToast(next === 'assist' ? '已开启 AI 助手代办（可逆小事，可撤销）' : '已关闭 AI 助手代办，仅提醒与建议')
      await refresh()
    } catch (e) {
      showToast(e.message || '调整 AI 授权失败')
    }
  }

  async function loadAIHub() {
    aiHubLoading.value = true
    aiHubError.value = ''
    try {
      const [weekly, actionsRes, logsRes] = await Promise.all([
        api.weeklyRecap(),
        api.aiActions({ limit: 30 }),
        api.watchLogs({ limit: 40 }),
      ])
      weeklyReview.value = weekly || null
      aiActionsList.value = (actionsRes && actionsRes.actions) || []
      aiLogs.value = (logsRes && logsRes.logs) || []
    } catch (e) {
      aiHubError.value = e.message || 'AI 值守室加载失败'
    } finally {
      aiHubLoading.value = false
    }
  }

  async function openAIHub() {
    aiHubOpen.value = true
    await loadAIHub()
  }

  async function acceptObservation(obs) {
    if (!obs || aiHubBusyId.value) return
    aiHubBusyId.value = `obs:${obs.id}`
    try {
      await api.acceptPreferenceObservation(obs.id)
      showToast('已采纳为默认偏好（可在 AI 记忆中修改或清空）')
      await loadAIHub()
    } catch (e) {
      showToast(e.message || '采纳偏好失败')
    } finally {
      aiHubBusyId.value = ''
    }
  }

  async function dismissObservation(obs) {
    if (!obs || aiHubBusyId.value) return
    aiHubBusyId.value = `obs:${obs.id}`
    try {
      await api.dismissPreferenceObservation(obs.id)
      showToast('已忽略这条偏好线索')
      await loadAIHub()
    } catch (e) {
      showToast(e.message || '忽略偏好失败')
    } finally {
      aiHubBusyId.value = ''
    }
  }

  async function undoAiAction(action) {
    if (!action || aiHubBusyId.value) return
    aiHubBusyId.value = `action:${action.id}`
    try {
      const res = await api.undoAiAction(action.id)
      const removed = res && res.removed_items ? `，并移除 ${res.removed_items} 条清单项` : ''
      showToast(`已撤销「${action.title}」${removed}`)
      await loadAIHub()
      await loadStandup({ generate: false })
      await refresh()
    } catch (e) {
      showToast(e.message || '撤销失败')
    } finally {
      aiHubBusyId.value = ''
    }
  }

  function copyDraft(text) {
    try {
      if (navigator && navigator.clipboard) {
        navigator.clipboard.writeText(String(text || ''))
        showToast('已复制搭子消息草稿（AI 不会自动发送）')
      } else {
        showToast('当前环境不支持自动复制，请手动选择文本复制')
      }
    } catch {
      showToast('复制失败，请手动选择文本复制')
    }
  }

  return {
    dailyBrief,
    dailyBriefBusy,
    standup,
    standupReplyBusy,
    standupReplyResult,
    standupError,
    adviceByCard,
    adviceRequested,
    adviceLoading,
    strategyOrder,
    strategyPlan,
    strategyLoading,
    strategyError,
    strategyBusyId,
    aiHubOpen,
    weeklyReview,
    aiActionsList,
    aiLogs,
    aiHubLoading,
    aiHubBusyId,
    aiHubError,
    loadStandup,
    loadDailyBrief,
    generateDailyBrief,
    loadPendingAdvice,
    submitStandupReply,
    confirmAgentProposal,
    rejectAgentProposal,
    acceptStrategyProposalFlow,
    rejectStrategyProposalFlow,
    acceptStrategyFromStandup,
    rejectStrategyFromStandup,
    loadStrategyPlan,
    openStrategy,
    applyStrategyOption,
    acceptProposalFromSheet,
    rejectProposalFromSheet,
    toggleAutonomy,
    loadAIHub,
    openAIHub,
    acceptObservation,
    dismissObservation,
    undoAiAction,
    copyDraft,
  }
}
