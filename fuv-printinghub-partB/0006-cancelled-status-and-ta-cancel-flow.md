# ADR 0006: `cancelled` as a Distinct Status, and the TA Cancel Flow

**Date:** June 2026
**Status:** Decided (v1)

## Context

Two situations stop a job without anything being *wrong* with the file:

1. **Overnight abandonment** — a multi-plate submission's owner never collects;
   the 7am sweep needs to terminate the un-started sibling plates (ADR 0001).
2. **TA cancel** — a TA deliberately calls off a job that is queued or actively
   printing.

Neither is a `failed` job. `CONTEXT.md` defines `failed` as an *error*
(corrupted mesh, non-manifold geometry, slicer crash, TA rejection of a flag).
Forcing abandonment/cancel into `failed` pollutes that meaning and produces a
false student message ("your print failed" when it didn't fail — it was called
off). But adding a status is not free: a new enum value ripples through the
worker, the status page, and every transition test.

## Decision

### `cancelled` is a new, distinct, terminal Plate Job status

Reachable two ways in v1: the 7am sweep (ADR 0001) and a TA cancel. Terminal —
the worker never re-picks a `cancelled` job. Semantically distinct from
`failed`: `failed` = errored, `cancelled` = called off / reclaimed. Student
messaging keys off the distinction.

### The TA cancel flow goes through Supabase, never the printer

A TA cancels by setting the Plate Job's `status` to `cancelled` in the Supabase
dashboard — the same muscle already used to resolve flagged jobs (ADR 0003).
This is the *only* entry point for cancel intent. The worker then reconciles:

1. TA writes `cancelled` to the Plate Job in **Supabase**. ← only place intent enters
2. Worker, next poll, sees a `cancelled` job. If it is mid-print, the worker
   commands **OctoPrint** to stop the print. ← worker is the only writer to hardware (ADR 0005)
3. Worker sets the Plate Job terminal `cancelled`; student status page shows
   "cancelled — please clear the bed."
4. **Printer record** is moved into the bed-clear gate (`awaiting_bed_clear`
   semantics), **not** straight to `available` — there is physical plastic on
   the bed. The printer has no `cancelled` status; "cancelled" is a job state,
   not a printer state.
5. **Sibling cancellation:** if the cancelled job belongs to a multi-plate
   submission, its un-started (`queued`) siblings are also set `cancelled` —
   otherwise a later plate prints after its project was called off.
6. On bed-clear tap, printer → `available`, `reserved_for_submission_id` nulled
   atomically (ADR 0002).

### Cancel and normal-finish converge

A mid-print cancel and a normal `PrintDone` both leave a dirty bed and both
route the *printer* through the bed-clear gate. They differ only in the *Plate
Job's* terminal status (`cancelled` vs `done`) and the student message. The
gate logic does not branch on *why* the bed is dirty.

## Alternatives Considered

**`failed` with a `reason` field** — rejected. Pollutes the meaning of
`failed`, breaks any stats/messaging keyed on it, and reintroduces the
"one status, two meanings distinguished by a reason field" anti-pattern the
team explicitly rejected for `flagged` vs `failed` in the v1.1 data model.

**TA cancels via FDM Monster / OctoPrint / PrusaLink** — rejected. Stops the
hardware without informing Supabase → split-brain. See ADR 0005.

**Cancelled mid-print printer goes straight to `available`** — rejected. Leaves
a half-printed blob on the bed; the next job would collide with it. Must pass
through the bed-clear gate.

## Consequences

- New enum value `cancelled` on Plate Job status; worker assignment query
  already filters to `queued`, so `cancelled` is simply never selected — no
  special handling needed beyond the one-time stop command for a mid-print
  cancel.
- Worker gains a "mid-print cancel" branch: detect `cancelled` on a
  currently-printing job → issue OctoPrint stop → route printer to bed-clear.
- Sibling-cancellation logic is shared between the 7am sweep and TA cancel.
- Status page and any notifications must render `cancelled` distinctly from
  `failed`.
- TAs need Supabase dashboard write access to the Plate Job table (already
  required by ADR 0003).
