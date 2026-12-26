# warden - zero-output triage kit

Builds the ranked triage queue of boards/companies the decay monitor flags as zero-output,
plus the "silent" list-universe zeros the monitor never covered. The kit lives once, in
this repo; the scheduled CI build is the only builder.

## What builds, when

`.github/workflows/sup-warden-build.yml` runs daily at 07:25Z (after the 06:00Z decay
monitor publish). It downloads the previous silent state from R2, reads the monitor and
the pool index from R2 and the company list from the aggregator submodule, runs
`python3 .github/scripts/warden/warden_queue.py build`, then uploads to R2:

- `data/warden_triage_queue.json` - the queue artifact (hard-fail upload: silence must
  never look clean).
- `data/warden_silent_state.json` - the rolling silent-state snapshot (first-seen ages,
  carry dispositions under `@carry:` keys). The state lives once, on R2; a build never
  resets it - missing or corrupt state exits loud, never re-baselines.

## What the queue holds

Top-level: `generated_at`, `monitor_generated_at`, `count`, `oldest_age_days`,
`median_age_days`, `carried` (`count`, `next_due`), `by_match_basis`, `by_marker`,
`sources`, and the `alarm` block: `sup_companies_over_7d`, `identity_fragile_over_7d`,
`list_silent_over_7d`, `queue_over_50`, `queue_monitor`, `queue_list_silent`.
`rows[]` holds one row per board: `board` (the board id - stored as `board`, never as
`key`), `company`, `ats`, `slug`, `owner`, `source` (`monitor` or `list`), `age_days`,
`first_flagged`, `flags`, `match_basis`, `baseline_tech_us`, and carried/disposition
fields. Rows are ranked oldest-first, owner-tagged. A monitor row's age is computed against
the monitor's `generated_at`; a list-silent row's age counts from its first observation in
the silent state.

## How a session reads it

From a clone (boto3 + `~/.secrets/r2-zjp.env`):

    python3 .github/scripts/warden/warden_packet.py packet <board-id>

reads the artifact straight from R2, probes that board's family plus the other canned
families, and emits an evidence packet with a verdict-class recommendation and routing
hint. `--artifact PATH` reads a local copy instead. A lane check reads
`data/warden_triage_queue.json` from R2 directly. Carry/adjudicate changes go through
`warden_queue.py disposition <board-id> <YYYY-MM-DD>` (writes the R2 state; `--dry-run`
prints only).

## Local dry runs (env overrides)

A manual build writes nothing to R2 and nothing to any workspace - point everything at
temp paths:

    WARDEN_ARTIFACT=<tmp>/queue.json WARDEN_SILENT_STATE=<tmp>/state.json \
    python3 .github/scripts/warden/warden_queue.py build

- `WARDEN_ARTIFACT`, `WARDEN_SILENT_STATE` - local copies of the two artifacts. Unset,
  the state is the R2 object itself (a local build reads it, and reports newly observed
  first-seen keys without persisting them), and an artifact write without
  `WARDEN_ARTIFACT` fails loud - the daily CI build is the only builder.
- `WARDEN_LIST_PATH` - company list; default is the in-repo submodule
  `.github/scripts/aggregator/lib/fetchers/company-list.json`.
- `WARDEN_CSV_PATH` - indexed-not-served marker ledger (columns `company`, `ats`,
  `slug`, `indexed_not_served`). No copy lives in this repo; unset (CI), the marker
  pass is a no-op and `by_marker` reports the zeros.
- `WARDEN_SECRETS` - R2 credentials file; default `~/.secrets/r2-zjp.env`.

Every build re-reads the artifact it wrote (the READ-BACK line).

## Self-tests

    python3 .github/scripts/warden/warden_queue.py --self-test
    python3 .github/scripts/warden/warden_packet.py --self-test

Both are fixture-based: no R2, no real-company network (the packet plants fixtures on
127.0.0.1 and fails on any probe that leaves localhost; the queue writes only the system temp
dir). Both must pass after any edit.

## Boundaries

- The kit never issues verdicts. Packets carry a recommendation + routing hint only;
  the lead judges (verdict classes: LIVE-UNFETCHED, MOVED, MOVED-CANDIDATE,
  STALE-DATED-CANDIDATE, NEW-TENANT-GRACE, EMPTY, GONE, UNPROBED-RETRY,
  UNPROBED-FAMILY).
- A zero-output row never finalizes as stale-dated/EMPTY/GONE without a recorded
  relocation pass. The packet runs it automatically on every zero-pool row (same-family
  dehyphenated variants included; budget <=10 probes; `truncated: true` means families
  went unsearched - re-probe the remainder first).
- No pipeline edits: no company-list mutation, no CSV custody, no fetcher code changes,
  no registry writes. CI writes only its own output surface (queue, silent state).
- The silent state is never silently reset (see above); escalate to the lead when a
  detection is ambiguous (dead vs moved vs tarpit). A single flap is not an escalation;
  the artifact being stale but within the 48h gate is not one either.
