# What's left

Rewritten 28 Nov 2026 against `main` (2f7c535, with #39 to #44 merged) and the
open draft PRs #45 to #53. The full list with effort and benefit is the
"F1 platform enhancement list" doc; the deploy path is in the
"Production readiness grade" doc and DEPLOY.md.

## Blocking a public deploy

Prepared in code (#53); these steps need Deepu's hands on the server:

- [ ] **Provision the VM and point DNS at it** before Caddy's first start, or
      ACME fails and backs off (DEPLOY.md section 1).
- [ ] **Rotate secrets on the server.** The table in DEPLOY.md section 2: new
      `JWT_SECRET`, `MONGO_PASSWORD` and Tinker key made on the box, never
      through a transcript; revoke the old Anthropic key.
- [ ] **`scripts/deploy_preflight.sh` passes**, then the first
      `docker-compose.prod.yml` run. It has never been executed: read the logs.
- [ ] **Security policy to enforcing.** OpenF1, F1's image server and jsdelivr
      are now in the CSP. Load the pages listed in DEPLOY.md with the console
      open, then rename the header.

Done in #53: race replays and simulations rate limited, /docs hidden in
production, index.html and the service worker sent no-cache, live recordings
and the F1TV token on volumes, frontend image on Node 22. The Vite security
upgrade (8.0 to 8.1.6+) is in #52.

## Running on the Mac

- [ ] **Switch the Mac from the rebuild branch to `main`** and restart.
- [ ] **Install the launchd agents** (`scripts/mac/install_launchd.sh`): services
      restart on their own, backups and the retrain report are scheduled.
- [ ] **Tailscale for the phone** (README, "Opening it on a phone"); after #52,
      Add to Home Screen gives a full-screen app.
- [ ] **Backups off the machine.** Point `BACKUP_DIR` at iCloud Drive or another disk.
- [ ] **An outside uptime check**, so a dead Mac is noticed.

## Runs owed on the Mac (they need its data)

The commands are in the December runbook in the project's notes.

- [ ] #45 late-race blend, #46 pre-quali win re-test, #47 qualifying forecast:
      each PR is gated on its backtest.
- [ ] #49 wet-race corrector: `scripts/fit_wet_corrector.py`, then `--write`
      only if it clears its gate. `scripts/backtest_sim_runs.py` (300 vs 10,000
      live sims) is in the same PR.
- [ ] #48 season report after Abu Dhabi, the 2027 dry run, and the
      pre-season testing backtest.
- [ ] **Bernie against the question set.** `python scripts/bernie_eval.py`, then
      `--ask --stream` (streaming has never run against live Tinker), and
      again with #51's lookups on.

## Verification owed

- [ ] **Regulation retrieval misses referred-to articles.** "How many power unit
      elements before a penalty" returns B8.2.8, which refers to B8.2.2-B8.2.4
      without containing them. #41 follows those cross-references. Re-check
      with the question set.
- [ ] **Paddock news against the live feeds** after any deploy:
      `curl -X POST localhost:8001/news/refresh`, both outlets `new`, not `error`.

## Forecast quality, known

- [ ] Late in a race the live forecast is too wide: "order holds" beats its
      podium probabilities at 90%. #45 is the fix, gated on its backtest.
- [ ] The live NN corrector is off in the wet. #49 adds a separate wet
      corrector. It ships without an artifact, so nothing changes until it is
      fitted and passes.
- [ ] The linear lap model (PR #31) failed replay and stays off.

Done in #50: gaps to lapped cars come from the timing screen (the car ahead's
gap plus the interval), no longer estimated.

## Not built

- Track map with live car positions: no position data.

## Decided — do not reopen

- Weather as a model input: backtested, no gain; display only.
- TUM timing database and undercut-f1: no gain.
- Circuit-character features: measured twice, withheld twice.
- Bookmaker odds: a Track record benchmark at most, never a model input;
  parked until a usable feed exists.
