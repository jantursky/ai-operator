<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, type Rules } from './api'

const saved = ref<Rules | null>(null)
const draft = ref<Rules | null>(null)
const maxEuros = ref<number | string>(50)
const busy = ref(false)
const error = ref('')

type Toggle = Exclude<keyof Rules, 'refund_max_cents'>

const rows: { key: Toggle; title: string; detail: string }[] = [
  { key: 'refund', title: 'Refunds', detail: 'Pay out the refund and email the customer.' },
  { key: 'complaint', title: 'Warranty complaints', detail: 'Open the complaint and email the next steps.' },
  { key: 'reject', title: 'Declined requests', detail: 'Tell the customer a return or complaint cannot be accepted.' },
  { key: 'shipment', title: 'Shipment status', detail: 'Tell the customer where their order is.' },
  { key: 'clarify', title: 'Clarifying questions', detail: 'Ask for an order number or which item they mean.' },
  { key: 'escalate', title: 'Handovers', detail: 'Tell the customer a colleague will get back to them.' },
]

const next = computed<Rules | null>(
  () => draft.value && { ...draft.value, refund_max_cents: Math.round(Number(maxEuros.value) * 100) },
)
const dirty = computed(() => JSON.stringify(next.value) !== JSON.stringify(saved.value))
const validMax = computed(() => {
  const cents = next.value?.refund_max_cents ?? 0
  return cents >= 1 && cents <= 20_000
})

function show(rules: Rules) {
  saved.value = rules
  draft.value = { ...rules }
  maxEuros.value = rules.refund_max_cents / 100
}

onMounted(async () => {
  try {
    show(await api.rules())
  } catch (e) {
    error.value = (e as Error).message
  }
})

async function save() {
  if (!next.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    show(await api.saveRules(next.value))
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="rules">
    <header>
      <h2>Rules</h2>
      <p class="lead">
        Choose what the agent may do without asking. Everything else waits in the inbox for approval.
        Changes apply to new tickets; tickets already waiting stay with you.
      </p>
    </header>

    <p v-if="error" class="notice error">{{ error }}</p>

    <template v-if="draft">
      <div class="card rule-list">
        <div v-for="row in rows" :key="row.key" class="rule">
          <label class="rule-main">
            <span class="rule-text">
              <span class="rule-title">{{ row.title }}</span>
              <span class="meta">{{ row.detail }}</span>
            </span>
            <span class="mode" :class="{ auto: draft[row.key] }">
              {{ draft[row.key] ? 'Automatic' : 'Needs approval' }}
            </span>
            <input v-model="draft[row.key]" type="checkbox" role="switch" class="switch" :disabled="busy" />
          </label>
          <label v-if="row.key === 'refund' && draft.refund" class="rule-limit">
            <span>Only up to</span>
            <span class="money">
              <input v-model="maxEuros" type="number" min="1" max="200" step="1" :disabled="busy" />
              <span>€</span>
            </span>
            <span class="meta">Larger refunds wait for you. The shop never refunds more than €200 per order on its own.</span>
          </label>
        </div>
      </div>

      <p class="meta">
        An email for which the agent found no source in your policies always waits, whatever is set here.
      </p>

      <p v-if="!validMax" class="notice error">The refund limit has to be between €1 and €200.</p>
      <div class="buttons">
        <button class="primary" :disabled="!dirty || !validMax || busy" @click="save">Save rules</button>
        <button v-if="dirty" :disabled="busy" @click="saved && show(saved)">Discard</button>
      </div>
    </template>
  </div>
</template>
