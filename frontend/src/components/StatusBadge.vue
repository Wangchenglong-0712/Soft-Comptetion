<script setup>
import { computed } from 'vue'

const props = defineProps({ status: { type: String, required: true } })

const LABELS = {
  draft: ['草稿', ''],
  watching: ['蹲守中', 'blue'],
  triggered: ['已触发·等确认', 'amber'],
  executing: ['执行中', 'amber'],
  executed: ['已成交', 'green'],
  expired: ['已过期', ''],
  cancelled: ['已终止', ''],
  pending: ['待确认', 'amber'],
  confirmed: ['已确认', 'green'],
  rejected: ['已拒绝', ''],
  created: ['创建', ''],
  activated: ['生效', 'blue'],
  matched: ['事件匹配', 'blue'],
  notified: ['已推送', 'blue'],
  updated: ['自动更新', 'blue'],
  blocked: ['已拦截', 'red'],
  execution_failed: ['执行失败', 'red'],
}

const label = computed(() => (LABELS[props.status] || [props.status, ''])[0])
const cls = computed(() => (LABELS[props.status] || ['', ''])[1])
</script>

<template>
  <span class="badge" :class="cls">{{ label }}</span>
</template>
