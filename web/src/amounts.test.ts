import assert from 'node:assert/strict'
import { test } from 'node:test'
import { amountWarning, amountsInCents } from './amounts.ts'

const cases: [string, number[]][] = [
  ['The refund of 89.00 EUR has been issued.', [8900]],
  ['We refunded €89', [8900]],
  ['We refunded € 89,5', [8950]],
  ['Vrátili sme 89,00 €.', [8900]],
  ['EUR 1,234.50 in total', [123450]],
  ['1.234,50 € spolu', [123450]],
  ['1 234 euros', [123400]],
  ['24 EUR and 19 EUR, 43 EUR together', [2400, 1900, 4300]],
  ['89.00 EUR, yes, €89', [8900]],
  ['Order 1042, size 41, within 14 days.', []],
]

for (const [text, expected] of cases) {
  test(text, () => assert.deepEqual(amountsInCents(text), expected))
}

test('matching amount gives no warning', () => {
  assert.equal(amountWarning('refund of 89.00 EUR', 8900), null)
})

test('different amount gives a warning', () => {
  assert.match(amountWarning('refund of 189 EUR', 8900)!, /€189\.00.*€89\.00/)
})

test('amount without a refund gives a warning', () => {
  assert.match(amountWarning('we sent you €20', null)!, /does not refund anything/)
})
