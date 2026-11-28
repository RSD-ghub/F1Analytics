import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import NextRace from '../pages/NextRace'
import Live from '../pages/Live'
import TrackRecord from '../pages/TrackRecord'
import { stubApi } from './fetch'

function at(path, element, pattern = path) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes><Route path={pattern} element={element} /></Routes>
    </MemoryRouter>,
  )
}

const FRAME = (lap, extra = {}) => ({
  lap, flag: '', corrected: false,
  cars: [
    { driver: 'Lando Norris', team: 'McLaren', position: 1, win: 0.6, podium: 0.9, points: 1,
      expected_position: 1.4, gap: 0, compound: 'MEDIUM', tyre_age: lap, stops: 0, retired: false },
    { driver: 'Oscar Piastri', team: 'McLaren', position: 2, win: 0.4, podium: 0.8, points: 1,
      expected_position: 1.8, gap: 1.1, compound: 'MEDIUM', tyre_age: lap, stops: 0, retired: false },
  ],
  ...extra,
})

describe('pages render, and say so when the API is down', () => {
  it.each([
    ['/next-race', <NextRace />],
    ['/track-record', <TrackRecord />],
    ['/live', <Live />],
  ])('%s shows an unavailable message, not a crash', async (path, element) => {
    stubApi({})
    at(path, element)
    expect((await screen.findAllByText(/unavailable/i)).length).toBeGreaterThan(0)
  })

  it('a web page where data was expected names the proxy problem', async () => {
    stubApi({ '/track-record': new Response('<!doctype html><html></html>', {
      status: 200, headers: { 'content-type': 'text/html' } }) })
    at('/track-record', <TrackRecord />)
    expect(await screen.findByText(/not reaching core-api/i)).toBeTruthy()
  })
})

describe('Live replay', () => {
  it('shows the running order, and moves to a lap with the slider', async () => {
    stubApi({
      '/blog': { season: 2026, seasons: [2026], weekends: [{ round: 21, race_name: 'Las Vegas Grand Prix', has_run: true }] },
      '/live/now': { live: false, frames: [] },
      '/live-replay/2026/21': {
        race_name: 'Las Vegas Grand Prix', total_laps: 50, runs: 300, wet: false, network: true,
        frames: [FRAME(0), FRAME(18, { pit_calls: [
          { driver: 'Oscar Piastri', position: 2, compound: 'MEDIUM', tyre_age: 18, stops: 0, chance: 0.7,
            must_stop: true, next_compound: 'HARD', undercut_on: 'Lando Norris', undercut_gain: 1.6, gap_ahead: 1.1 },
        ] })],
        result: [{ driver: 'Lando Norris', team: 'McLaren', position: 1, status: 'Finished' }],
      },
    })
    at('/live/2026/21', <Live />, '/live/:season/:round')
    expect(await screen.findByText('Las Vegas Grand Prix')).toBeTruthy()
    expect(screen.getAllByText('Lando Norris').length).toBeGreaterThan(0)
    expect(screen.getByText('Before the start')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Lap'), { target: { value: '1' } })
    expect(await screen.findByText('After lap 18')).toBeTruthy()
  })
})
