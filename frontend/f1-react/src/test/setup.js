import { afterEach, vi } from 'vitest'
import { cleanup } from '@testing-library/react'

// jsdom lacks these; the pages use them for charts and the globe.
class Observer { observe() {} unobserve() {} disconnect() {} }
globalThis.ResizeObserver ??= Observer
globalThis.IntersectionObserver ??= Observer
window.matchMedia ??= () => ({ matches: false, addEventListener() {}, removeEventListener() {} })
window.scrollTo = () => {}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})
