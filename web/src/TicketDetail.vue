<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { amountWarning } from './amounts'
import { api, type TicketDetails, type TicketStatus } from './api'
import StatusBadge from './StatusBadge.vue'

const props = defineProps<{ id: string; status?: TicketStatus }>()
const emit = defineEmits<{ changed: [] }>()

const ticket = ref<TicketDetails | null>(null)
const body = ref('')
const itemIds = ref<number[]>([])
const reason = ref('')
const rejecting = ref(false)
const busy = ref(false)
const error = ref('')
// Version of the proposal the form was filled from. Edits are kept until it changes.
let formVersion: number | null = null

const refund = computed(() => ticket.value?.proposal?.actions.find((a) => a.kind === 'refund'))
const email = computed(() => ticket.value?.proposal?.actions.find((a) => a.kind === 'send_email'))
const complaint = computed(() =>
  ticket.value?.proposal?.actions.find((a) => a.kind === 'open_complaint'),
)
const warning = computed(() =>
  amountWarning(body.value, refund.value?.payload.expected_amount_cents ?? null),
)
const approveLabel = computed(() => {
  if (refund.value) return `Approve: refund ${euros(refund.value.payload.expected_amount_cents)} and send`
  if (complaint.value) return 'Approve: open complaint and send'
  return 'Approve and send'
})
const pending = computed(() => ticket.value?.proposal?.status === 'pending')
const itemsChanged = computed(
  () =>
    !!refund.value &&
    [...itemIds.value].sort().join() !== [...refund.value.payload.item_ids].sort().join(),
)

function show(next: TicketDetails) {
  ticket.value = next
  const version = next.proposal?.version ?? null
  if (version !== formVersion) {
    formVersion = version
    body.value = email.value?.payload.body ?? ''
    itemIds.value = [...(refund.value?.payload.item_ids ?? [])]
  }
}

async function load() {
  try {
    show(await api.get(props.id))
  } catch (e) {
    error.value = (e as Error).message
  }
}

async function act(call: (version: number) => Promise<TicketDetails>) {
  if (busy.value || formVersion === null) return
  busy.value = true
  error.value = ''
  try {
    show(await call(formVersion))
    rejecting.value = false
  } catch (e) {
    error.value = (e as Error).message
    await load()
  } finally {
    busy.value = false
    emit('changed')
  }
}

async function retry() {
  busy.value = true
  error.value = ''
  try {
    show(await api.retry(props.id))
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
    emit('changed')
  }
}

const approve = () => act((v) => api.approve(props.id, v, body.value))
const reject = () => act((v) => api.reject(props.id, v, reason.value))
const recalculate = () => act((v) => api.changeItems(props.id, v, itemIds.value))

watch(() => props.status, load, { immediate: true })

const usd = (value: number | null) => {
  if (value === null) return 'unknown'
  return value > 0 && value < 0.0001 ? '<$0.0001' : `$${value.toFixed(4)}`
}
const words = (value: string) => value.replaceAll('_', ' ')
const outcome = computed(() => {
  const t = ticket.value
  if (!t?.outcome) return ''
  const name = words(t.outcome)
  return name[0].toUpperCase() + name.slice(1) + (t.outcome_reason ? ` · ${words(t.outcome_reason)}` : '')
})
const day = (iso: string) =>
  new Date(`${iso}T00:00`).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
const euros = (cents: number) => `€${(cents / 100).toFixed(2)}`
</script>

<template>
  <div v-if="ticket" class="detail">
    <header>
      <div>
        <h2>{{ ticket.sender }}</h2>
        <p class="meta">Received {{ day(ticket.received_on) }}</p>
      </div>
      <StatusBadge :status="ticket.status" />
    </header>

    <section>
      <h3>Customer message</h3>
      <pre class="message">{{ ticket.message }}</pre>
    </section>

    <p v-if="ticket.status === 'processing'" class="notice">The agent is working on this ticket.</p>

    <div v-if="ticket.status === 'error'" class="notice error">
      <p>{{ ticket.error }}</p>
      <button :disabled="busy" @click="retry">Retry</button>
    </div>

    <section v-if="ticket.proposal" class="proposal">
      <h3>
        {{ pending ? 'Proposed by the agent' : 'Proposal' }}
        <span v-if="outcome" class="outcome">{{ outcome }}</span>
      </h3>

      <p v-if="ticket.status === 'done'" class="notice success">
        {{ ticket.proposal.approved_by === 'rule' ? 'Approved automatically by your rules and executed.' : 'Approved and executed.' }}
      </p>
      <p v-if="ticket.proposal.status === 'rejected'" class="notice">
        Rejected, nothing was executed. {{ ticket.proposal.reason }}
      </p>
      <p v-if="ticket.proposal.status === 'failed'" class="notice error">
        Approved, but the shop refused it: {{ ticket.proposal.error }}. Handle this ticket manually.
      </p>

      <div v-if="refund" class="action">
        <h4>Refund {{ euros(refund.payload.expected_amount_cents) }}</h4>
        <p class="meta">Order {{ refund.payload.order_id }}</p>
        <label v-for="item in ticket.order_items" :key="item.id" class="item">
          <input
            v-model="itemIds"
            type="checkbox"
            :value="item.id"
            :disabled="!pending || busy || item.refunded"
          />
          <span>{{ item.name }}</span>
          <span class="price">{{ euros(item.price_cents) }}</span>
        </label>
        <div v-if="pending && itemsChanged" class="recalculate">
          <button :disabled="busy || !itemIds.length" @click="recalculate">
            Recalculate refund and rewrite email
          </button>
          <span class="meta">Your edits to the email text will be replaced.</span>
        </div>
      </div>

      <div v-if="complaint" class="action">
        <h4>Open a warranty complaint</h4>
        <p class="meta">Order {{ complaint.payload.order_id }}</p>
        <div
          v-for="item in ticket.order_items.filter((i) => complaint!.payload.item_ids.includes(i.id))"
          :key="item.id"
          class="item"
        >
          {{ item.name }}
        </div>
      </div>

      <div v-if="email" class="action">
        <h4>Email to {{ email.payload.to }}</h4>
        <p v-if="pending && ticket.proposal.missing_source" class="notice warning">
          The agent found no source in your policies for this reply, so it did not write one.
          Write the email yourself or reject.
        </p>
        <textarea v-if="pending" v-model="body" rows="10" :disabled="busy" aria-label="Email text" />
        <pre v-else class="message">{{ email.payload.body }}</pre>
        <p v-if="pending && warning" class="notice warning" role="status">{{ warning }}</p>
      </div>

      <div v-if="ticket.proposal.citations.length" class="sources">
        <h3>Sources</h3>
        <figure v-for="(c, i) in ticket.proposal.citations" :key="i">
          <blockquote>{{ c.quote }}</blockquote>
          <figcaption>{{ c.document }} / {{ c.heading }}</figcaption>
        </figure>
      </div>

      <p v-if="error" class="notice error">{{ error }}</p>

      <div v-if="pending && !rejecting" class="buttons">
        <button class="primary" :disabled="busy || itemsChanged || !body.trim()" @click="approve">
          {{ approveLabel }}
        </button>
        <button :disabled="busy" @click="rejecting = true">Reject</button>
      </div>
      <div v-if="pending && rejecting" class="reject">
        <input v-model="reason" placeholder="Why? (optional)" aria-label="Rejection reason" />
        <div class="buttons">
          <button class="danger" :disabled="busy" @click="reject">Reject, handle manually</button>
          <button :disabled="busy" @click="rejecting = false">Cancel</button>
        </div>
      </div>
    </section>

    <details v-if="ticket.trace.spans.length">
      <summary>
        Trace: {{ usd(ticket.trace.cost_usd) }},
        {{ (ticket.trace.input_tokens + ticket.trace.output_tokens).toLocaleString('en') }} tokens
      </summary>
      <table class="trace">
        <thead>
          <tr>
            <th>Call</th>
            <th>Model</th>
            <th class="num">Time</th>
            <th class="num">Tokens in</th>
            <th class="num">Tokens out</th>
            <th class="num">Cost</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(s, i) in ticket.trace.spans" :key="i">
            <td>
              <code>{{ s.name }}</code>
              <span v-if="s.error" class="span-error">{{ s.error }}</span>
            </td>
            <td>{{ s.model ?? 'MCP' }}</td>
            <td class="num">{{ (s.duration_ms / 1000).toFixed(2) }} s</td>
            <td class="num">{{ s.input_tokens || '' }}</td>
            <td class="num">{{ s.output_tokens || '' }}</td>
            <td class="num">{{ s.kind === 'tool' ? '' : usd(s.cost_usd) }}</td>
          </tr>
        </tbody>
      </table>
    </details>

    <details v-if="ticket.steps.length">
      <summary>Agent steps</summary>
      <pre class="steps">{{ ticket.steps.join('\n') }}</pre>
    </details>
  </div>
  <p v-else-if="error" class="notice error">{{ error }}</p>
</template>
