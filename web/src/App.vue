<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, type TicketSummary } from './api'
import Evals from './Evals.vue'
import Rules from './Rules.vue'
import StatusBadge from './StatusBadge.vue'
import TicketDetail from './TicketDetail.vue'

const tickets = ref<TicketSummary[]>([])
const route = ref(location.hash.slice(1))
const error = ref('')
const loadingSamples = ref(false)
let timer: number | undefined

const view = computed(() => (route.value === 'evals' || route.value === 'rules' ? route.value : 'inbox'))
const selectedId = computed(() => (view.value === 'inbox' && route.value ? route.value : null))
const waiting = computed(() => tickets.value.filter((t) => t.status === 'waiting').length)
// Remembered so that coming back to the inbox reopens the same ticket.
let lastTicket = selectedId.value ?? ''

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

function go(to: string) {
  if (selectedId.value) lastTicket = selectedId.value
  route.value = to
  history.replaceState(null, '', to ? `#${to}` : location.pathname)
}

onMounted(() => {
  refresh()
  timer = window.setInterval(refresh, 2000)
})
onUnmounted(() => window.clearInterval(timer))
</script>

<template>
  <div class="shell">
    <nav class="topbar">
      <span class="brand">
        <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
          <rect x="4" y="4" width="10" height="10" rx="2.5" transform="rotate(45 9 9)" fill="#ff6363" />
          <path d="M6.4 9.1l1.8 1.8 3.5-3.6" fill="none" stroke="#fff" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        AI operator
      </span>
      <div class="tabs">
        <button :class="{ active: view === 'inbox' }" @click="go(lastTicket)">
          Inbox
          <span v-if="waiting" class="count">{{ waiting }}</span>
        </button>
        <button :class="{ active: view === 'evals' }" @click="go('evals')">Evals</button>
        <button :class="{ active: view === 'rules' }" @click="go('rules')">Rules</button>
      </div>
      <button class="primary" :disabled="loadingSamples" @click="loadSamples">Load sample tickets</button>
    </nav>

    <div v-if="view === 'inbox'" class="inbox">
      <aside class="panel list">
        <p v-if="error" class="notice error">{{ error }}</p>
        <p v-if="!tickets.length && !error" class="empty">No tickets yet.</p>
        <ul>
          <li v-for="t in tickets" :key="t.id">
            <button class="row" :class="{ selected: t.id === selectedId }" @click="go(t.id)">
              <span class="row-top">
                <span class="sender">{{ t.sender }}</span>
                <StatusBadge :status="t.status" />
              </span>
              <span class="preview">{{ t.message }}</span>
            </button>
          </li>
        </ul>
      </aside>
      <main class="panel content">
        <TicketDetail
          v-if="selectedId"
          :key="selectedId"
          :id="selectedId"
          :status="tickets.find((t) => t.id === selectedId)?.status"
          @changed="refresh"
        />
        <p v-else class="empty">Select a ticket.</p>
      </main>
    </div>
    <main v-else class="panel content page">
      <Evals v-if="view === 'evals'" />
      <Rules v-else />
    </main>
  </div>
</template>
