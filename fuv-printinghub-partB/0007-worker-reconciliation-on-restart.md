# ADR 0007: Worker Reconciliation on Restart (Crash Recovery)

**Date:** June 2026
**Status:** Decided

## Context

The worker is the only live component in the system — Supabase is data at rest;
nothing transitions until the worker reads state and acts. The worker runs as a
process on a physical makerspace laptop on the campus Wi-Fi, both of which are
documented as unreliable (the founding premise of this project). Therefore the
worker **will** crash at arbitrary moments — power, Wi-Fi, OS updates, lid
closed — and it has no memory between poll cycles. Whenever it restarts, its own
prior writes to Supabase may have been interrupted mid-action, so Supabase's
belief can diverge from physical reality.

Two crash moments produce the **same observable state** — `Plate Job = printing`
in Supabase, but the OctoPrint printer reports idle — yet require **opposite**
correct actions:

- **Moment 1 — crash during assignment.** The worker marked the job `printing`
  but died before sending G-code to OctoPrint. Nothing ever printed. The bed is
  empty. Correct action: throw the job away (it never ran).
- **Moment 2 — crash during a real print.** The print started correctly; the
  worker then died for unrelated reasons; the print finished while the worker
  was dead; OctoPrint went idle because it is **done**. A finished part is
  sitting on the bed. Correct action: advance the job to `awaiting_bed_clear`
  so the student is told to collect it.

A naive worker ("query `queued` jobs, assign, sleep, repeat") cannot tell these
apart and will either trash completed prints or strand jobs forever. "Is the
printer printing?" is the **wrong question** — its answer is identical in both
moments.

## Decision

### Reconciliation runs first, every wake-up

Before assigning any new work, the worker runs a reconciliation pass over every
Plate Job that Supabase believes is `printing`. The worker does not trust the
database on wake-up; it audits it against OctoPrint ground truth and heals
divergences. This makes the loop **idempotent and reconcilable** — running it
repeatedly always converges to correct state, because it reads ground truth
rather than trusting its own possibly-interrupted past writes.

### The distinguishing question is "what did you last finish?", not "are you busy?"

OctoPrint retains last-job state (filename + completion %). The worker uses
this, plus two supporting mechanisms, to tell Moment 1 from Moment 2:

1. **Filename match.** G-code is uploaded to OctoPrint with a filename encoding
   the Plate Job ID, e.g. `platejob_<uuid>.gcode`. Reconciliation matches
   OctoPrint's last-job filename against the job the worker believes is on that
   printer. A match proves "the thing OctoPrint ran/finished is *my* job," not a
   stale print from earlier.

2. **Elapsed-time guard (`printing_started_at`).** When the worker marks a job
   `printing`, it stamps `printing_started_at`. A job only seconds old that
   shows idle is too fresh to judge (it may be mid-handshake / heating) — the
   worker **skips it and re-checks next cycle**. This single rule closes the
   double-print race: a just-assigned job is never eligible to be thrown away.

### Reconciliation logic (per `printing` job, on wake-up)

1. `printing_started_at` is only seconds ago → **too fresh; skip, re-check next
   poll.** (Closes the race / double-print window.)
2. Else query OctoPrint's current/last job for that printer.
3. OctoPrint currently printing, filename matches → healthy; leave `printing`.
4. OctoPrint idle, last job = my filename, 100% done → **Moment 2**: advance to
   `awaiting_bed_clear` (a finished part is on the bed).
5. OctoPrint idle, no matching job / unknown, and job has been `printing` a
   while → **Moment 1**: set the job `failed` and fire a Discord alert
   ("stranded during assignment, auto-failed").

### Bias: strand-and-surface over double-print

When the worker genuinely cannot tell whether a print never started or is just
starting, it biases toward **failing the job (terminal) and alerting a TA**,
never toward silently retrying. Rationale: a double-print silently burns
filament and a printer slot and the student only discovers it at collection; a
failed-and-alerted job is visible, cheap, and honest. Accepted cost: a job that
*was* about to print fine may occasionally be auto-failed if the worker polls
during the start-up race window — the student resubmits once. This is rare (only
on a crash mid-assignment) and cheap.

### Stranded jobs must be loud

A stranded job is set `failed` **and** raises a Discord alert — never left
silently in `printing`. A silently-stuck job recreates the exact manual-TA
triage burden this whole system exists to eliminate (student waits, gives up,
DMs a TA, TA digs in Supabase). "Stranding is fine" only holds if the strand is
visible.

## Alternatives Considered

**Ask OctoPrint only "are you printing?" (current state)** — rejected. The
answer is identical for Moment 1 and Moment 2 (both idle), so it cannot
distinguish "never started" from "finished while I was dead."

**On any `printing`+idle divergence, reset to `queued` and retry** — rejected as
the default. Risks double-printing when the worker polls during OctoPrint's
start-up window (job received, not yet reporting "printing"). The elapsed-time
guard plus strand-bias is preferred.

**Pushed events / webhooks to avoid the gap** — already rejected in ADR 0005
(fire-and-forget over unreliable network silently strands jobs). Reconciliation
by polling is the deliberate alternative.

## Consequences

- New field `Plate Job.printing_started_at: timestamp | null`, stamped when the
  job transitions to `printing`.
- G-code filenames must encode the Plate Job ID (`platejob_<uuid>.gcode`) so
  reconciliation can match OctoPrint's last-job filename to a job.
- The worker's poll loop gains a reconciliation pass that runs **before**
  assignment on every cycle, not just at startup.
- Reconciliation depends on reading OctoPrint's job/last-job endpoint, not only
  printer connection state.
- Moment-2 auto-advance to `awaiting_bed_clear` must still handle the printer's
  `reserved` status and the final-plate release path. Reconciliation reuses the
  *same* state-transition code as the live completion path (it reconstructs
  which transition should have fired and invokes it late), rather than a
  parallel recovery implementation that could drift — so the "is this the last
  plate?" and reservation handling are already solved by the normal logic.
- **Startup ordering: reconcile before the 7am sweep.** On a restart spanning
  the 7am boundary, reconciliation must run before the overnight sweep (ADR
  0001), because the sweep makes destructive decisions on Plate Job status and
  status is untrustworthy until reconciliation heals it. Fixed order:
  reconcile → sweep → resume normal polling.
- The fresh-job skip means a real print failure occurring within seconds of
  start is caught on a later cycle, not the first — acceptable.
