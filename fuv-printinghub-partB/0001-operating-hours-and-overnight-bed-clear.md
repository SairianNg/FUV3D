# ADR 0001: Operating Hours Enforcement and Overnight Bed-Clear Behavior

**Date:** June 2026  
**Status:** Decided

## Context

The student-facing submission form is a public URL accessible from any network. Without restriction, students could submit jobs at any hour — including late at night when the makerspace is unstaffed and no one is available to clear beds or respond to printer failures.

The makerspace has fixed staffed hours: **7am – 11pm**.

## Decision

### Submission window
The worker script and/or Supabase Edge Function will reject new job submissions outside the 7am–11pm window. The student-facing form will also disable the submit button outside these hours with a clear message ("Submissions open 7am–11pm").

### Active prints run to completion
A print that starts before 11pm and runs past 11pm is **never interrupted**. The worker script stops pulling new `queued` jobs at 11pm but allows any in-progress print to finish naturally. Killing a mid-print job wastes filament and leaves a messy bed.

### Overnight bed-clear auto-release
If a plate job finishes after 11pm and enters `awaiting_bed_clear` state, the student cannot realistically collect it until morning. Waiting indefinitely for their button tap would block the printer through the entire overnight period and into the next morning's queue.

**At 7am, the worker script automatically, for each Plate Job stuck in `awaiting_bed_clear` from the previous night:**
1. Transitions that Plate Job to `done` (it printed; it's genuinely finished)
2. **Cancels any un-started sibling Plate Jobs in the same Submission** (status `queued`) by setting them to `cancelled`. This is the critical step: without it, marking the stuck plate `done` makes the next sibling *eligible*, and the worker would resume printing an abandoned multi-plate project for a student who went home. The whole in-progress submission is treated as abandoned.
3. Releases the printer back to `available` **and nulls `reserved_for_submission_id` in the same write** (atomic, per ADR 0002 — an `available` printer must never carry a stale reservation FK)
4. Posts a Discord notification listing which printers need physical bed clearing before the queue starts

TAs are expected to physically clear those beds before the first job of the day starts printing.

Note: the stuck plate becomes `done`, its siblings become `cancelled`. The resulting submission (e.g. `[done, cancelled, cancelled]`) is *finished* under the derived-completion rule — every plate is in a terminal state.

### Ordering: reconciliation runs before the sweep

On a restart where the worker was down across the 7am boundary, the **reconciliation pass (ADR 0007) must run before the sweep.** The sweep makes destructive, irreversible decisions (marks `done`, cancels siblings, releases printers) based on Plate Job *status* — but after a crash, status is not trustworthy until reconciliation has audited it against OctoPrint. A job still legitimately printing at 7am (a long print started before 11pm, never interrupted) and a job that finished at 2am while the worker was dead can *both* read `printing` in a stale database — the same ambiguity reconciliation exists to resolve. If the sweep ran first on stale status it could cancel the siblings of, or release the printer under, a job that is physically still printing.

Therefore the fixed startup order is: **reconcile → sweep → resume normal polling.** The sweep is allowed to stay simple ("act on everything in `awaiting_bed_clear`") precisely *because* reconciliation runs first and guarantees that set is trustworthy — every job in `awaiting_bed_clear` is then genuinely a finished, uncollected overnight print, and every still-running print correctly reads `printing` and is ignored by the sweep.

## Alternatives Considered

**Wait indefinitely for student button tap** — rejected. A student who submits at 10:30pm and gets a completion email at midnight is unlikely to return before morning. Holding the printer reserved overnight kills morning throughput.

**IP-based access restriction** — considered as a way to prevent remote submissions, but rejected. IP blocking doesn't prevent a local student from submitting without intent to pick up, and it reintroduces network-dependency that the cloud-relay pattern was specifically designed to eliminate.

## Consequences

- Worker script needs a time-of-day check in its poll loop (stop pulling new jobs at 11pm, resume at 7am)
- Worker script needs a startup routine at 7am that scans for overnight stuck bed-clears before resuming normal polling
- TAs must check Discord each morning for the bed-clear alert before assuming printers are ready
- Students submitting near 11pm should see a warning if their estimated print time will run past closing (nice-to-have, not v1 blocker)
