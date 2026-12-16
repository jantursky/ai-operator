// Finds money amounts in free text, so the reviewer can be warned when the email
// says something different from the refund they are about to approve.

const NUMBER = String.raw`\d{1,3}(?:[  .,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?`
const CURRENCY = String.raw`(?:€|EUR\b|euros?\b)`
const AMOUNT = new RegExp(
  String.raw`(?:€|\bEUR)\s*(${NUMBER})|(?<![\d.,])(${NUMBER})\s*${CURRENCY}`,
  'gi',
)

function toCents(raw: string): number {
  const decimals = raw.match(/[.,](\d{1,2})$/)
  const whole = (decimals ? raw.slice(0, decimals.index) : raw).replace(/\D/g, '')
  return Number(whole) * 100 + (decimals ? Number(decimals[1].padEnd(2, '0')) : 0)
}

export function amountsInCents(text: string): number[] {
  const found = [...text.matchAll(AMOUNT)].map((m) => toCents(m[1] ?? m[2]))
  return [...new Set(found)]
}

const euros = (cents: number) => `€${(cents / 100).toFixed(2)}`

/** A warning for the reviewer, or null. `refundCents` is null when nothing is refunded. */
export function amountWarning(text: string, refundCents: number | null): string | null {
  const other = amountsInCents(text).filter((cents) => cents !== refundCents)
  if (!other.length) return null
  const mentioned = other.map(euros).join(', ')
  return refundCents === null
    ? `The email mentions ${mentioned}, but this proposal does not refund anything.`
    : `The email mentions ${mentioned}, but the refund you are approving is ${euros(refundCents)}.`
}
