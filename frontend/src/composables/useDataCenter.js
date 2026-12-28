// 「我的数据」数据主权中心：导出/删除/恢复码/迁移码/仅本地 AI/Web Push/通知自检/日历订阅。
// 从 UserView 抽离为 composable，保持模板绑定的 ref/函数名不变，降低大组件复杂度并便于单测。

import { ref } from 'vue'
import {
  api,
  ensureUser,
  getUserCreds,
  resetUserIdentity,
  setUserCreds,
  verifyUserCreds,
} from '../api.js'
import { connectWS } from '../ws.js'
import {
  pushSupportReason,
  subscriptionToPayload,
  urlBase64ToUint8Array,
} from '../utils/push.js'
import {
  buildWebcalUrl,
  decodeRecoveryCode,
  encodeRecoveryCode,
  summarizeNotifyTest,
} from '../utils/dataCenter.js'

export function useDataCenter({ showToast, refresh, onIdentityChanged }) {
  const dataSheetOpen = ref(false)
  const aiPolicy = ref(null)
  const aiPolicyBusy = ref(false)
  const aiInvocations = ref([])
  const aiStats = ref(null)
  const aiLedgerBusy = ref(false)
  const pushStatus = ref(null)
  const pushBusy = ref(false)
  const notifyStatus = ref(null)
  const notifyTestBusy = ref(false)
  const notifyTestResults = ref(null)
  const calendarStatus = ref(null)
  const calendarUrl = ref('')
  const calendarBusy = ref(false)
  const waitRecap = ref(null)
  const waitRecapBusy = ref(false)
  const dataBusy = ref('')
  const deleteArmed = ref(false)
  const recoveryCodeInput = ref('')
  const recoveryBusy = ref(false)
  const recoveryCopied = ref(false)
  const transferCode = ref(null)
  const transferCodeBusy = ref(false)
  const transferClaimInput = ref('')
  const transferClaimBusy = ref(false)

  async function loadAiPolicy() {
    try {
      const res = await api.getAiPolicy()
      aiPolicy.value = res.ai_policy || null
    } catch {
      aiPolicy.value = null
    }
  }

  async function loadAiInvocations() {
    if (aiLedgerBusy.value) return
    aiLedgerBusy.value = true
    try {
      const res = await api.myAiInvocations(30)
      aiInvocations.value = (res && res.invocations) || []
      aiStats.value = (res && res.stats) || null
    } catch {
      aiInvocations.value = []
      aiStats.value = null
    } finally {
      aiLedgerBusy.value = false
    }
  }

  async function loadPushStatus() {
    try {
      pushStatus.value = await api.pushStatus()
    } catch {
      pushStatus.value = null
    }
  }

  async function loadNotifyStatus() {
    try {
      notifyStatus.value = await api.notificationStatus()
    } catch {
      notifyStatus.value = null
    }
  }

  async function loadCalendarStatus() {
    try {
      const res = await api.calendarSubscriptionStatus()
      calendarStatus.value = res.subscription || null
    } catch {
      calendarStatus.value = null
    }
  }

  async function loadWaitRecap() {
    if (waitRecapBusy.value) return
    waitRecapBusy.value = true
    try {
      waitRecap.value = await api.waitRecap()
    } catch {
      waitRecap.value = null
    } finally {
      waitRecapBusy.value = false
    }
  }

  async function createCalendarSubscription() {
    if (calendarBusy.value) return
    if (
      calendarStatus.value &&
      calendarStatus.value.active &&
      !window.confirm('重新生成后旧日历订阅链接立即失效，确定继续吗？')
    ) {
      return
    }
    calendarBusy.value = true
    try {
      const res = await api.createCalendarSubscription()
      calendarStatus.value = res.subscription
        ? { ...res.subscription, active: res.subscription.active !== false }
        : null
      const path = res.subscription && res.subscription.path
      if (path) {
        calendarUrl.value = buildWebcalUrl(path, window.location.href)
      }
      showToast('日历订阅链接已生成：请复制后在系统日历中添加只读订阅')
    } catch (e) {
      showToast(e.message || '生成日历订阅链接失败')
    } finally {
      calendarBusy.value = false
    }
  }

  async function copyCalendarLink() {
    if (!calendarUrl.value) return
    try {
      await navigator.clipboard.writeText(calendarUrl.value)
      showToast('日历订阅链接已复制')
    } catch {
      showToast('复制失败，请长按输入框手动复制')
    }
  }

  async function revokeCalendarSubscription() {
    if (calendarBusy.value) return
    if (!window.confirm('撤销后旧日历订阅链接立即失效，确定撤销吗？')) return
    calendarBusy.value = true
    try {
      await api.revokeCalendarSubscription()
      calendarStatus.value = { active: false, label: null, created_at: null, last_used_at: null }
      calendarUrl.value = ''
      showToast('已撤销系统日历订阅，旧链接立即失效')
    } catch (e) {
      showToast(e.message || '撤销日历订阅失败')
    } finally {
      calendarBusy.value = false
    }
  }

  async function testNotifications() {
    if (notifyTestBusy.value) return
    notifyTestBusy.value = true
    try {
      const res = await api.testNotifications()
      notifyTestResults.value = res
      await loadNotifyStatus()
      showToast(summarizeNotifyTest(res).message)
    } catch (e) {
      showToast(e.message || '测试通知发送失败')
    } finally {
      notifyTestBusy.value = false
    }
  }

  async function enablePushNotify() {
    if (pushBusy.value) return
    const reason = pushSupportReason({
      isSecureContext: window.isSecureContext === true,
      hasServiceWorker: 'serviceWorker' in navigator,
      hasPushManager: 'PushManager' in window,
      hasNotification: 'Notification' in window,
    })
    if (reason) {
      showToast(reason)
      return
    }
    pushBusy.value = true
    try {
      const status = await api.pushStatus()
      pushStatus.value = status
      if (!status.enabled || !status.public_key) {
        showToast('服务端未启用 Web Push')
        return
      }
      const permission = await Notification.requestPermission()
      if (permission !== 'granted') {
        showToast('系统通知权限未授予；可在浏览器站点设置中允许通知')
        return
      }
      const registration = await navigator.serviceWorker.ready
      let subscription = await registration.pushManager.getSubscription()
      if (!subscription) {
        subscription = await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToUint8Array(status.public_key),
        })
      }
      const payload = subscriptionToPayload(subscription)
      await api.pushSubscribe(payload)
      await loadPushStatus()
      showToast('系统通知已开启：页面关闭后也会收到决策卡/提醒（需浏览器保持允许通知）')
    } catch (e) {
      showToast(e.message || '开启系统通知失败')
    } finally {
      pushBusy.value = false
    }
  }

  async function disablePushNotify() {
    if (pushBusy.value) return
    pushBusy.value = true
    try {
      if ('serviceWorker' in navigator) {
        const registration = await navigator.serviceWorker.ready
        const subscription = await registration.pushManager.getSubscription()
        if (subscription) {
          await api.pushUnsubscribe(subscription.endpoint)
          await subscription.unsubscribe().catch(() => {})
        }
      }
      await loadPushStatus()
      showToast('已关闭系统通知')
    } catch (e) {
      showToast(e.message || '关闭系统通知失败')
    } finally {
      pushBusy.value = false
    }
  }

  async function rotateRecoveryCode() {
    if (recoveryBusy.value) return
    if (!window.confirm('重新生成后旧恢复码与已迁移设备令牌立即失效，确定继续吗？')) return
    recoveryBusy.value = true
    try {
      const res = await api.rotateRecoveryCode()
      setUserCreds(res.user_id, res.user_secret)
      recoveryCopied.value = false
      connectWS({ userId: res.user_id, userSecret: res.user_secret })
      showToast('恢复码已重新生成，旧恢复码与已迁移设备已失效；请立即复制保存新恢复码')
    } catch (e) {
      showToast(e.message || '重新生成恢复码失败')
    } finally {
      recoveryBusy.value = false
    }
  }

  async function toggleAiPolicy() {
    if (aiPolicyBusy.value || !aiPolicy.value) return
    aiPolicyBusy.value = true
    try {
      const nextEnabled = !aiPolicy.value.cloud_ai_enabled
      const res = await api.updateAiPolicy(nextEnabled)
      aiPolicy.value = res.ai_policy || null
      showToast(
        nextEnabled
          ? '已允许云端 AI'
          : '已开启仅本地 AI：文本/截图/工具摘要不再发送到云端大模型'
      )
    } catch (e) {
      showToast(e.message || '更新 AI 数据边界失败')
    } finally {
      aiPolicyBusy.value = false
    }
  }

  function openDataSheet() {
    deleteArmed.value = false
    dataSheetOpen.value = true
    notifyTestResults.value = null
    calendarUrl.value = ''
    loadAiPolicy()
    loadAiInvocations()
    loadPushStatus()
    loadNotifyStatus()
    loadCalendarStatus()
    loadWaitRecap()
  }

  function closeDataSheet() {
    if (dataBusy.value) return
    dataSheetOpen.value = false
    deleteArmed.value = false
  }

  async function exportMyData() {
    if (dataBusy.value) return
    dataBusy.value = 'export'
    try {
      const pkg = await api.downloadMyData()
      showToast(`审计包已导出（${pkg.data.orders.length} 条委托 · ${pkg.data.receipts.length} 条回执）`)
    } catch (e) {
      showToast(e.message || '导出失败')
    } finally {
      dataBusy.value = ''
    }
  }

  async function copyRecoveryCode() {
    const creds = getUserCreds()
    if (!creds) {
      showToast('当前没有可备份的匿名身份')
      return
    }
    const code = encodeRecoveryCode(creds)
    try {
      await navigator.clipboard.writeText(code)
      recoveryCopied.value = true
      setTimeout(() => (recoveryCopied.value = false), 3000)
      showToast('身份恢复码已复制，请妥善保管（等同于登录凭证）')
    } catch {
      window.prompt('复制身份恢复码（等同于登录凭证，请勿泄露）', code)
    }
  }

  async function restoreIdentity() {
    if (recoveryBusy.value) return
    let creds
    try {
      creds = decodeRecoveryCode(recoveryCodeInput.value)
    } catch (e) {
      showToast(e.message || '恢复码格式不正确')
      return
    }
    recoveryBusy.value = true
    try {
      const me = await verifyUserCreds(creds.userId, creds.userSecret)
      setUserCreds(creds.userId, creds.userSecret)
      await onIdentityChanged(me.user_id)
      recoveryCodeInput.value = ''
      deleteArmed.value = false
      dataSheetOpen.value = false
      connectWS({ userId: creds.userId, userSecret: creds.userSecret })
      showToast(`已恢复匿名身份 ${me.user_id}`)
      await refresh()
    } catch (e) {
      showToast(e.status === 401 ? '恢复码无效或身份已不存在' : e.message || '身份恢复失败')
    } finally {
      recoveryBusy.value = false
    }
  }

  async function generateTransferCode() {
    if (transferCodeBusy.value) return
    transferCodeBusy.value = true
    try {
      const res = await api.createTransferCode()
      transferCode.value = res.transfer_code
      showToast('设备迁移码已生成，10 分钟内有效且仅可使用一次')
    } catch (e) {
      showToast(e.message || '生成迁移码失败')
    } finally {
      transferCodeBusy.value = false
    }
  }

  async function claimTransferIdentity() {
    if (transferClaimBusy.value) return
    transferClaimBusy.value = true
    try {
      const res = await api.claimTransferCode(transferClaimInput.value, 'new-device')
      setUserCreds(res.user_id, res.user_secret)
      await onIdentityChanged(res.user_id)
      transferClaimInput.value = ''
      deleteArmed.value = false
      dataSheetOpen.value = false
      connectWS({ userId: res.user_id, userSecret: res.user_secret })
      showToast(`已迁移到新设备身份 ${res.user_id}`)
      await refresh()
    } catch (e) {
      showToast(e.message || '迁移码无效或已过期')
    } finally {
      transferClaimBusy.value = false
    }
  }

  async function deleteMyData() {
    if (dataBusy.value) return
    dataBusy.value = 'delete'
    try {
      const res = await api.deleteMyData()
      resetUserIdentity()
      const creds = await ensureUser()
      await onIdentityChanged(creds.userId)
      deleteArmed.value = false
      dataSheetOpen.value = false
      connectWS({ userId: creds.userId, userSecret: creds.userSecret })
      showToast(`已删除 ${res.deleted.orders} 条委托及全部记录，并生成新的匿名身份`)
      await refresh()
    } catch (e) {
      showToast(e.message || '删除失败')
    } finally {
      dataBusy.value = ''
    }
  }

  return {
    dataSheetOpen,
    aiPolicy,
    aiPolicyBusy,
    aiInvocations,
    aiStats,
    aiLedgerBusy,
    loadAiInvocations,
    pushStatus,
    pushBusy,
    notifyStatus,
    notifyTestBusy,
    notifyTestResults,
    calendarStatus,
    calendarUrl,
    calendarBusy,
    waitRecap,
    waitRecapBusy,
    loadWaitRecap,
    dataBusy,
    deleteArmed,
    recoveryCodeInput,
    recoveryBusy,
    recoveryCopied,
    transferCode,
    transferCodeBusy,
    transferClaimInput,
    transferClaimBusy,
    openDataSheet,
    closeDataSheet,
    exportMyData,
    copyRecoveryCode,
    restoreIdentity,
    rotateRecoveryCode,
    generateTransferCode,
    claimTransferIdentity,
    toggleAiPolicy,
    enablePushNotify,
    disablePushNotify,
    testNotifications,
    createCalendarSubscription,
    copyCalendarLink,
    revokeCalendarSubscription,
    deleteMyData,
  }
}
