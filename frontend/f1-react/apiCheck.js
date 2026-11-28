/**
 * A dev-server check that /api really reaches core-api.
 *
 * The dashboard once ran for twenty days on a dev server whose proxy had gone
 * stale: every /api call came back as the app's own index.html, and the pages
 * quietly showed nothing. This asks core-api's /health through the same
 * target the proxy uses when the dev server starts, then every few minutes,
 * and prints a loud line in the terminal when the answer changes.
 */

const INTERVAL_MS = 5 * 60 * 1000

export async function probe(target, fetchImpl = fetch) {
  try {
    const res = await fetchImpl(`${target.replace(/\/$/, '')}/health`, {
      signal: AbortSignal.timeout(4000),
    })
    const type = res.headers.get('content-type') || ''
    if (!res.ok) return { ok: false, why: `core-api answered ${res.status}` }
    if (!type.includes('json')) return { ok: false, why: `core-api answered with ${type || 'no content type'}, not JSON` }
    return { ok: true, why: 'core-api is answering' }
  } catch (err) {
    return { ok: false, why: `core-api is not reachable at ${target} (${err.message || err})` }
  }
}

export default function apiCheck(target, { interval = INTERVAL_MS, fetchImpl } = {}) {
  return {
    name: 'f1-api-check',
    apply: 'serve',
    configureServer(server) {
      let last = null
      const check = async () => {
        const result = await probe(target, fetchImpl)
        if (last === null || result.ok !== last) {
          const line = result.ok
            ? `  /api -> ${target}: ${result.why}`
            : `\n  !! /api -> ${target}: ${result.why}.\n  !! Every page will be empty until it answers. Start core-api, then reload.\n`
          server.config.logger[result.ok ? 'info' : 'warn'](line, { timestamp: true })
        }
        last = result.ok
      }
      server.httpServer?.once('listening', check)
      const timer = setInterval(check, interval)
      timer.unref?.()
      server.httpServer?.once('close', () => clearInterval(timer))
    },
  }
}
