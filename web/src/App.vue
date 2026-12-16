<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, demo, type TicketSummary } from './api'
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
    if (demo && !route.value && tickets.value.length) go(tickets.value[0].id)
  } catch (e) {
    error.value = `Cannot load tickets: ${(e as Error).message}`
  }
}

async function loadSamples() {
  if (demo) return location.reload()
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
        <svg width="22" height="22" viewBox="0 0 256 256" aria-hidden="true">
          <path fill="#f1eee9" d="M12 197H61L152 76L141 59H116Z" />
          <path fill="#ff6363" d="M153 134.5L173 108.2Q175 106 177 108.2L244 197H196Z" />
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
      <button :disabled="loadingSamples" @click="loadSamples">
        {{ demo ? 'Reset demo' : 'Load sample tickets' }}
      </button>
    </nav>

    <p v-if="demo" class="demo-note">
      Recorded runs of the real agent on a fake shop. Edit, approve or reject anything: nothing is sent,
      and a reload starts over.
    </p>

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
