import { describe, expect, it } from 'vitest'
import { probe } from './apiCheck.js'

const reply = (status, type) => async () => new Response('{}', { status, headers: { 'content-type': type } })

describe('the dev-server /api check', () => {
  it('passes only when core-api answers JSON', async () => {
    expect((await probe('http://x', reply(200, 'application/json'))).ok).toBe(true)
    expect((await probe('http://x', reply(200, 'text/html'))).why).toMatch(/not JSON/)
    expect((await probe('http://x', reply(502, 'application/json'))).why).toMatch(/502/)
    const down = await probe('http://x', async () => { throw new Error('ECONNREFUSED') })
    expect(down.ok).toBe(false)
    expect(down.why).toMatch(/not reachable/)
  })
})
