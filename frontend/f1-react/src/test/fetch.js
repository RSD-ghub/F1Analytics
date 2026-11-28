import { vi } from 'vitest'

/** Stub fetch with a table of path prefix -> JSON body (or a Response). */
export function stubApi(routes, { fallback = 503 } = {}) {
  const fetch = vi.fn(async (url) => {
    const path = String(url).replace(/^\/api/, '')
    const key = Object.keys(routes).sort((a, b) => b.length - a.length).find((k) => path.startsWith(k))
    if (key === undefined) {
      return new Response(JSON.stringify({ detail: 'down' }), {
        status: fallback, headers: { 'content-type': 'application/json' } })
    }
    const value = routes[key]
    if (value instanceof Response) return value
    return new Response(JSON.stringify(value), { status: 200, headers: { 'content-type': 'application/json' } })
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}
