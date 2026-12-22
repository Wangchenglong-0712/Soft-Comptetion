<script setup>
import { computed } from 'vue'

const props = defineProps({ status: { type: String, required: true } })

const LABELS = {
  draft: ['待确认', ''],
  watching: ['盯着中', 'blue'],
  triggered: ['等你确认', 'amber'],
  executing: ['处理中', 'amber'],
  awaiting_payment: ['待付款', 'amber'],
  executed: ['已订好', 'green'],
  expired: ['已到期', ''],
  cancelled: ['已取消', ''],
  pending: ['等你确认', 'amber'],
  confirmed: ['已确认', 'green'],
  rejected: ['不要了', ''],
  created: ['新建委托', ''],
  activated: ['开始盯了', 'blue'],
  matched: ['蹲到了', 'blue'],
  notified: ['已通知', 'blue'],
  updated: ['已更新', 'blue'],
  price_locked: ['已锁价', 'blue'],
  payment_confirmed: ['已付款', 'green'],
  payment_abandoned: ['没付款', ''],
  blocked: ['已拦下', 'red'],
  execution_failed: ['下单没成', 'red'],
  card_expired: ['超时放下', 'amber'],
  payment_change_notice: ['报价有变', 'amber'],
  payment_expiring: ['待付款催办', 'amber'],
  trip_reminder: ['出行提醒', 'blue'],
  data_deleted: ['已清理数据', 'red'],
}

const pair = computed(() => LABELS[props.status] || [props.status, ''])
</script>

<template>
  <span class="badge" :class="pair[1]">{{ pair[0] }}</span>
</template>
