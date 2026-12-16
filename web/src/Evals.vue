<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api, type EvalRun, type EvalRunSummary } from './api'

const runs = ref<EvalRunSummary[]>([])
const aId = ref('')
const bId = ref('')
const a = ref<EvalRun | null>(null)
const b = ref<EvalRun | null>(null)
const error = ref('')
const loaded = ref(false)

onMounted(async () => {
  try {
    runs.value = await api.evalRuns()
    const full = runs.value.filter((r) => !r.partial)
    bId.value = full[0]?.id ?? ''
    aId.value = full[1]?.id ?? ''
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loaded.value = true
  }
})

async function load(id: string) {
  if (!id) return null
  try {
    return await api.evalRun(id)
  } catch (e) {
    error.value = (e as Error).message
    return null
  }
}

watch(aId, async (id) => {
  const run = await load(id)
  if (id === aId.value) a.value = run
})
watch(bId, async (id) => {
  const run = await load(id)
  if (id === bId.value) b.value = run
})

const columns = computed(() => [a.value, b.value].filter((r): r is EvalRun => r !== null))

// Cases that failed in at least one of the selected runs, in dataset-independent order.
const failures = computed(() => {
  const ids = new Set(columns.value.flatMap((r) => r.cases.filter((c) => !c.passed).map((c) => c.id)))
  return [...ids].sort().map((id) => ({
    id,
    message: columns.value.flatMap((r) => r.cases).find((c) => c.id === id)!.message,
    results: columns.value.map((run) => ({ run, result: run.cases.find((c) => c.id === id) })),
  }))
})

const problems = (checks: Record<string, string | null>) =>
  Object.entries(checks).filter((e): e is [string, string] => e[1] !== null)

const usd = (value: number | null) => (value === null ? 'unknown' : `$${value.toFixed(4)}`)
const label = (r: EvalRunSummary) =>
  `${r.label} (${r.passed}/${r.total}, ${new Date(r.created_at).toLocaleString()})`
</script>

<template>
  <div class="evals">
    <h2>Evals</h2>
    <p v-if="error" class="notice error">{{ error }}</p>
    <p v-if="loaded && !runs.length && !error" class="empty-inline">
      No runs yet. Start one with <code>uv run aiop eval</code>.
    </p>

    <template v-if="runs.length">
      <div class="pickers">
        <label>
          <span>Compare</span>
          <select v-model="aId">
            <option value="">none</option>
            <option v-for="r in runs" :key="r.id" :value="r.id">{{ label(r) }}</option>
          </select>
        </label>
        <label>
          <span>with</span>
          <select v-model="bId">
            <option value="">none</option>
            <option v-for="r in runs" :key="r.id" :value="r.id">{{ label(r) }}</option>
          </select>
        </label>
      </div>

      <table v-if="columns.length">
        <thead>
          <tr>
            <th></th>
            <th v-for="r in columns" :key="r.id">{{ r.label }}</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th>Passed</th>
            <td v-for="r in columns" :key="r.id">{{ r.passed }} / {{ r.total }}</td>
          </tr>
          <tr>
            <th>Model</th>
            <td v-for="r in columns" :key="r.id">{{ r.model }}</td>
          </tr>
          <tr>
            <th>Cost per ticket</th>
            <td v-for="r in columns" :key="r.id">{{ usd(r.cost_per_ticket_usd) }}</td>
          </tr>
          <tr>
            <th>Median time</th>
            <td v-for="r in columns" :key="r.id">{{ r.median_seconds?.toFixed(1) }} s</td>
          </tr>
          <tr>
            <th>Judge calibration</th>
            <td v-for="r in columns" :key="r.id">{{ r.calibration.correct }} / {{ r.calibration.total }}</td>
          </tr>
          <tr>
            <th>Code</th>
            <td v-for="r in columns" :key="r.id"><code>{{ r.git ?? 'unknown' }}</code></td>
          </tr>
        </tbody>
      </table>

      <template v-if="failures.length">
        <h3>Failed in at least one run</h3>
        <details v-for="f in failures" :key="f.id" class="case">
          <summary>
            <code>{{ f.id }}</code>
            <span
              v-for="x in f.results"
              :key="x.run.id"
              class="badge"
              :data-status="!x.result ? '' : x.result.passed ? 'done' : 'failed'"
            >
              {{ x.run.label }}: {{ !x.result ? 'not run' : x.result.passed ? 'passed' : 'failed' }}
            </span>
          </summary>
          <h4>Customer message</h4>
          <pre class="message">{{ f.message }}</pre>
          <template v-for="x in f.results" :key="x.run.id">
            <template v-if="x.result">
              <h4>{{ x.run.label }}</h4>
              <pre class="message">{{ x.result.email || '(no email drafted)' }}</pre>
              <ul class="problems">
                <li v-for="[name, text] in problems(x.result.checks)" :key="name">
                  <code>{{ name }}</code> {{ text }}
                </li>
              </ul>
            </template>
          </template>
        </details>
      </template>
    </template>
  </div>
</template>
