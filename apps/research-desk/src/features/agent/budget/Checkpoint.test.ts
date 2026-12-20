import { expect, it } from 'vitest'

import { checkpointValue } from './Checkpoint'

it('accepts a positive earlier threshold in the unit of the selected meter', () => {
  expect(checkpointValue({ meter: 'model_calls', amount: '12' }, 30)).toEqual({ meter: 'model_calls', value: 12 })
  expect(checkpointValue({ meter: 'tool_calls', amount: '1' }, 30)).toEqual({ meter: 'tool_calls', value: 1 })
  for (const amount of ['0,01', '0.01']) {
    expect(checkpointValue({ meter: 'cost_micros', amount }, 20000)).toEqual({ meter: 'cost_micros', value: 10000 })
  }
  for (const amount of ['', '0', '-1', '1.5', '30', '31']) {
    expect(checkpointValue({ meter: 'model_calls', amount }, 30)).toBeUndefined()
  }
  expect(checkpointValue({ meter: 'cost_micros', amount: '1' }, undefined)).toBeUndefined()
  expect(checkpointValue({ meter: 'cost_micros', amount: '0.0000001' }, 20000)).toBeUndefined()
})
