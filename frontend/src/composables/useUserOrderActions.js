// 用户端订单操作 composable：付款闭环（截图核验/确认/放弃）与真实查价。
// 从 UserView.vue 拆出，降低页面脚本复杂度，便于单测/复用。

import { reactive, ref } from 'vue'
import { api } from '../api.js'
import {
  formatPaymentProof,
  proofAnalysisSummary,
  validatePaymentProof,
} from '../utils/order.js'

export function useUserOrderActions({ showToast, refresh, readImageFile }) {
  const refreshingOrder = ref(null)
  const payOrderNos = reactive({})
  const payAmounts = reactive({})
  const proofAnalysis = reactive({})
  const proofAnalyzing = ref(null)

  function onProofImageChange(order, event) {
    const file = event.target.files && event.target.files[0]
    if (event.target) event.target.value = ''
    if (!file) return
    readImageFile(file, async (img) => {
      proofAnalyzing.value = order.id
      delete proofAnalysis[order.id]
      try {
        const res = await api.analyzePaymentProof(order.id, {
          image_base64: img.base64,
          image_media_type: img.type,
        })
        proofAnalysis[order.id] = res
        const fields = res.fields || {}
        if (fields.order_no) payOrderNos[order.id] = fields.order_no
        if (fields.paid_amount !== null && fields.paid_amount !== undefined) {
          payAmounts[order.id] = fields.paid_amount
        }
        showToast(proofAnalysisSummary(res))
      } catch (e) {
        showToast(e.message || '付款截图核验失败，请手动核对')
      } finally {
        if (proofAnalyzing.value === order.id) proofAnalyzing.value = null
      }
    })
  }

  async function confirmPay(order) {
    try {
      const orderNo = String(payOrderNos[order.id] || '').trim()
      const proof = validatePaymentProof(
        orderNo,
        payAmounts[order.id],
        order.payment ? order.payment.total : null
      )
      if (!proof.ok) {
        showToast(proof.message)
        return
      }
      if (proof.priceChanged) {
        // 明确告知用户会按实际支付金额记录差额，不阻断待付款确认
        showToast(proof.message)
      }
      const proofId = proofAnalysis[order.id] ? proofAnalysis[order.id].invocation_id : null
      const { order: updated, done, payment_receipt: paymentReceipt } = await api.confirmPayment(
        order.id,
        proof.body.order_no,
        proof.body.paid_amount,
        proofId
      )
      delete payOrderNos[order.id]
      delete payAmounts[order.id]
      delete proofAnalysis[order.id]
      const verifiedNote = formatPaymentProof(paymentReceipt && paymentReceipt.proof)
      const suffix = `${orderNo ? `（订单 ${orderNo}）` : ''}${verifiedNote ? ` · ${verifiedNote}` : ''}`
      if (done) showToast(`已确认付款，订好了${suffix}`)
      else showToast(`已确认付款，继续帮你盯剩下的 ${updated.quantity} 张${suffix}`)
      await refresh()
    } catch (e) {
      showToast(e.message)
      await refresh()
    }
  }

  async function abandonPay(order) {
    try {
      await api.abandonPayment(order.id)
      showToast('好，没付就继续帮你盯着')
      await refresh()
    } catch (e) {
      showToast(e.message)
      await refresh()
    }
  }

  async function refreshRealPrice(order) {
    if (refreshingOrder.value) return
    refreshingOrder.value = order.id
    try {
      const res = await api.refreshOrderPrice(order.id)
      const stats = res.stats || {}
      if (res.pending || stats.pending) {
        showToast('已开始在后台定向查价，完成后会推送结果')
      } else if (stats.skipped || stats.skipped_locked) {
        showToast(
          stats.skipped_locked
            ? '后台正在巡检，稍后会自动重试本单'
            : '真实价格源暂时熔断，稍后会自动重试'
        )
      } else if (stats.events > 0) {
        showToast(`真实查价完成：命中 ${stats.events} 个符合条件价格，已生成提醒`)
      } else if ((stats.failed || 0) >= (stats.queries || 1) && stats.failed > 0) {
        showToast('真实价格源暂时不可用，已记录健康状态，稍后自动重试')
      } else {
        showToast(`真实查价完成：查询 ${stats.queries || 0} 条日期，暂无符合条件的新低价`)
      }
      await refresh()
    } catch (e) {
      showToast(e.message || '真实查价失败')
    } finally {
      if (refreshingOrder.value === order.id) refreshingOrder.value = null
    }
  }

  return {
    refreshingOrder,
    payOrderNos,
    payAmounts,
    proofAnalysis,
    proofAnalyzing,
    onProofImageChange,
    confirmPay,
    abandonPay,
    refreshRealPrice,
  }
}
