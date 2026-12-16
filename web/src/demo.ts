// API for the public demo: serves recorded agent runs and simulates the human's part in memory.
// Nothing is sent anywhere; a reload brings back the recorded state.
import type { Api, EvalRun, Rules, TicketDetails } from './api'

interface Recording {
  tickets: TicketDetails[]
  rules: Rules
  evals: EvalRun[]
}

let recording: Promise<Recording> | undefined
const load = () =>
  (recording ??= import('../demo/recording.json').then(
    (module) => structuredClone(module.default) as unknown as Recording,
  ))

const copy = <T>(value: T): T => JSON.parse(JSON.stringify(value))

async function find(id: string) {
  const ticket = (await load()).tickets.find((t) => t.id === id)
  if (!ticket) throw new Error('No such ticket.')
  return ticket
}

async function pending(id: string, version: number) {
  const ticket = await find(id)
  if (ticket.proposal?.status !== 'pending' || ticket.proposal.version !== version) {
    throw new Error('This proposal has already been decided.')
  }
  return { ticket, proposal: ticket.proposal }
}

export const demoApi: Api = {
  list: async () =>
    (await load()).tickets.map(({ id, sender, message, received_on, created_at, status }) => ({
      id, sender, message, received_on, created_at, status,
    })),
  get: async (id) => copy(await find(id)),
  approve: async (id, version, body) => {
    if (!body.trim()) throw new Error('The email cannot be empty.')
    const { ticket, proposal } = await pending(id, version)
    for (const action of proposal.actions) {
      if (action.kind === 'send_email') action.payload.body = body
      if (action.kind === 'refund') {
        for (const item of ticket.order_items) {
          if (action.payload.item_ids.includes(item.id)) item.refunded = true
        }
      }
    }
    proposal.status = 'done'
    proposal.approved_by = 'human'
    ticket.status = 'done'
    return copy(ticket)
  },
  reject: async (id, version, reason) => {
    const { ticket, proposal } = await pending(id, version)
    proposal.status = 'rejected'
    proposal.reason = reason
    ticket.status = 'rejected'
    return copy(ticket)
  },
  changeItems: async () => {
    throw new Error('Recalculating calls the model, which this demo does not do. Run the app locally to try it.')
  },
  retry: async (id) => copy(await find(id)),
  loadSamples: async () => {
    recording = undefined
    return (await load()).tickets.map((t) => t.id)
  },
  rules: async () => copy((await load()).rules),
  saveRules: async (rules) => copy(((await load()).rules = rules)),
  evalRuns: async () => (await load()).evals.map(({ cases: _, ...summary }) => summary),
  evalRun: async (id) => {
    const run = (await load()).evals.find((r) => r.id === id)
    if (!run) throw new Error('No such run.')
    return run
  },
}
