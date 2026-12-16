<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { api, type TicketSummary } from './api'
import Evals from './Evals.vue'
import StatusBadge from './StatusBadge.vue'
import TicketDetail from './TicketDetail.vue'

const tickets = ref<TicketSummary[]>([])
const selectedId = ref<string | null>(location.hash.slice(1) || null)
const error = ref('')
const loadingSamples = ref(false)
let timer: number | undefined

async function refresh() {
  try {
    tickets.value = await api.list()
    error.value = ''
  } catch (e) {
    error.value = `Cannot load tickets: ${(e as Error).message}`
  }
}

async function loadSamples() {
  loadingSamples.value = true
  try {
    await api.loadSamples()
    await refresh()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loadingSamples.value = false
  }
}

function select(id: string) {
  selectedId.value = id
  history.replaceState(null, '', `#${id}`)
}

onMounted(() => {
  refresh()
  timer = window.setInterval(refresh, 2000)
})
onUnmounted(() => window.clearInterval(timer))
</script>

<template>
  <div class="layout">
    <aside>
      <header>
        <h1>Inbox</h1>
        <button :disabled="loadingSamples" @click="loadSamples">Load sample tickets</button>
      </header>
      <p v-if="error" class="notice error">{{ error }}</p>
      <p v-if="!tickets.length && !error" class="empty">No tickets yet.</p>
      <button class="row nav" :class="{ selected: selectedId === 'evals' }" @click="select('evals')">
        Evals
      </button>
      <ul>
        <li v-for="t in tickets" :key="t.id">
          <button class="row" :class="{ selected: t.id === selectedId }" @click="select(t.id)">
            <span class="row-top">
              <span class="sender">{{ t.sender }}</span>
              <StatusBadge :status="t.status" />
            </span>
            <span class="preview">{{ t.message }}</span>
          </button>
        </li>
      </ul>
    </aside>
    <main>
      <Evals v-if="selectedId === 'evals'" />
      <TicketDetail
        v-else-if="selectedId"
        :key="selectedId"
        :id="selectedId"
        :status="tickets.find((t) => t.id === selectedId)?.status"
        @changed="refresh"
      />
      <p v-else class="empty">Select a ticket.</p>
    </main>
  </div>
</template>
