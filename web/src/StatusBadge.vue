<script setup lang="ts">
import type { TicketStatus } from './api'

defineProps<{ status: TicketStatus }>()

const labels: Record<TicketStatus, string> = {
  processing: 'Working',
  waiting: 'Needs approval',
  done: 'Done',
  rejected: 'Rejected',
  failed: 'Needs manual handling',
  error: 'Error',
}
</script>

<template>
  <span class="badge" :data-status="status">{{ labels[status] }}</span>
</template>
