# PRD: FUV 3D PrintingHub — Part B: Worker Loop, Reconciliation, Cancel, Slicing & Health
**Version:** 1.0
**Date:** June 2026
**Author:** Fulbright University Vietnam Makerspace TA
**Status:** Ready for Development (pending seam confirmation + tracker publish)
**Scope:** Part B — the live worker process: poll loop, crash recovery, TA cancel, slicing pipeline, and health monitoring. Builds on Part A (data model & state machine, PRD v1.1) and ADRs 0001–0008.

---

## Problem Statement

The data model (Part A) is inert — it only describes states. The worker is the
only live component that reads those states and acts: it assigns jobs, drives
printers, slices uploads, and recovers from its own crashes. It runs as a single
process on one makerspace laptop on an unreliable campus network, so it *will*
die at arbitrary moments, and on restart its own past writes to Supabase may
have been interrupted mid-action. Without deliberate design, a worker crash
silently strands jobs (printer idle, database says `printing`, student told
nothing), double-prints (retrying a job that was actually mid-start), trashes
completed prints (treating a finished-while-dead job as a failure), or freezes
entirely while slicing a large model — taking reconciliation down with it.

## Solution

A worker whose poll loop, on every cycle, **reconciles before it assigns** —
auditing what Supabase believes against what OctoPrint physically reports, and
healing divergences — then sweeps overnight stragglers, then assigns new work.
Slicing runs as a non-blocking subprocess that talks only to Supabase (so it can
later move to a second machine for free). A heartbeat and slice-duration alerts
make a struggling worker visible to TAs before printers strand. All printer
control flows through the single writer (the worker → OctoPrint); all intent
flows through the single source of truth (Supabase).

## User Stories

1. As a student, I want my submission to keep showing accurate status even if the worker crashed and restarted, so that I am never lied to about whether my print is running.
2. As a student, I want a print that finished while the worker was offline to still tell me "come collect it", so that a completed part is never silently lost.
3. As a student, I want a job that never actually started (worker died mid-assignment) to be marked failed and not silently stuck, so that I know to resubmit.
4. As a student, I want to never receive two copies of a print I submitted once, so that my filament and a printer slot are not wasted.
5. As a student, I want to see a "received / slicing / ready" status between submitting and my plates appearing, so that I do not think the system broke during the upload-and-slice window.
6. As a student, I want to be told clearly if my file could not be sliced at all, so that I know the failure happened before any plate was made and I should fix my model.
7. As a student, I want my print job to be cancellable by a TA without my other unrelated submissions being affected, so that cancellation is precise.
8. As a student with a multi-plate project, I want a cancellation of one plate to cancel my remaining un-started plates too, so that no later plate prints after my project was called off.
9. As a TA, I want to cancel any job (queued or mid-print) by editing its status in Supabase, so that I use one safe verb and never desync the system by stopping a printer directly.
10. As a TA, I want a Discord alert when a job is auto-failed after a crash, so that stranded jobs are visible and not discovered by a complaining student.
11. As a TA, I want a Discord alert when the worker stops sending heartbeats, so that I learn the laptop froze before four printers silently strand.
12. As a TA, I want a Discord warning when a slice is taking unusually long, so that I learn a stress-test or oversized file is overloading the laptop before it freezes.
13. As a TA, I want the morning startup to reconcile crashed state before the 7am sweep runs, so that the sweep never cancels siblings of or releases a printer under a job that is physically still printing.
14. As the system, I want reconciliation to run before assignment on every poll cycle, so that I never assign work based on a stale or interrupted database.
15. As the system, I want to distinguish "print never started" from "print finished while I was dead" despite identical Supabase status, so that I throw away the former and advance the latter to bed-clear.
16. As the system, I want to skip judging a job that only just entered `printing`, so that I do not double-print a job that is mid-startup and has not yet reported.
17. As the system, I want to bias toward failing-and-alerting over silently retrying when genuinely ambiguous, so that I never waste filament on a double-print.
18. As the system, I want slicing to run as a subprocess and not block the poll loop, so that a large model never freezes reconciliation and assignment.
19. As the system, I want slicing to communicate only through Supabase, so that slicing can later be moved to another machine without any model or worker change.
20. As the system, I want to stop pulling new `queued` jobs outside 7am–11pm but never interrupt an active print, so that no job starts when the makerspace is unstaffed.
21. As an operator, I want to add a second slicing machine later by running the same module against the same Supabase plus an atomic claim, so that scaling slicing is a deployment change, not a redesign.

## Implementation Decisions

(Full rationale lives in the ADRs; this is the synthesis.)

- **Single writer to hardware; intent through Supabase.** The worker is the only component that commands printers (via the OctoPrint API). All TA/student intent is a write to Supabase. FDM Monster / OctoPrint UIs / PrusaLink are read-only; using them to change state desyncs the system. (ADR 0005)
- **Polling, not pushed events.** The worker learns printer state by polling each OctoPrint on its loop, never via webhooks — a dropped fire-and-forget event over the unreliable network would silently strand a job. (ADR 0005)
- **Poll-loop order: reconcile → cancel handling → sibling cleanup → sweep (7am only) → assign.** Reconciliation runs before anything destructive, every cycle. Cancel handling (mid-print stop + bed-clear routing) runs before the sweep so cancelled printers don't appear available. (ADR 0001, 0006, 0007)
- **Reconciliation distinguishes the two crash moments** via OctoPrint last-job (filename match against `platejob_<uuid>.gcode`) + a `printing_started_at` freshness guard. Never-started → `failed` + Discord alert; finished-while-dead → `awaiting_bed_clear`. Reuses the live state-transition code, not a parallel recovery path. (ADR 0007)
- **Strand-and-surface bias.** When ambiguous, fail terminal + alert rather than retry; accept the rare cost of failing a job that would have printed. (ADR 0007)
- **`cancelled` is a distinct terminal Plate Job status.** TA sets it in Supabase; worker stops OctoPrint if mid-print, routes the printer through the bed-clear gate (dirty bed), and cancels un-started siblings. (ADR 0006)
- **Cancel and normal-finish converge** on the printer-side bed-clear path; they differ only in the Plate Job's terminal status and the student message. (ADR 0006)
- **Submission carries a stored pre-plate status** (`received | slicing | sliced | slice_failed`) for the window before Plate Jobs exist; completion stays derived from Plate Jobs once they exist. Pre-plate failures live on the Submission (`slice_failed`). (ADR 0008, CONTEXT)
- **Non-blocking subprocess slicing, Supabase-only interface**, relocatable to the school PC in v2/v3 via an atomic `claimed_by` claim. (ADR 0008)
- **Health: heartbeat + slice-duration alert + optional resource monitor**, all to Discord; heartbeat staleness framed as safety-critical. (ADR 0008)
- **Schema additions:** `Plate Job.printing_started_at`; `Submission.status / claimed_by / slicing_started_at`; `worker_last_heartbeat`.

## Testing Decisions

Tests verify externally observable behavior — what the system does as seen from
outside — not internal implementation. The crash/reconciliation transitions are
the primary new test surface, and they are testable by simulating OctoPrint
responses and Supabase state without real printers.

- **Reconciliation — unit/integration (simulated OctoPrint + Supabase):**
  - `printing` in Supabase + OctoPrint reports same filename at 100% → job advances to `awaiting_bed_clear`.
  - `printing` in Supabase + OctoPrint idle, no matching filename, job older than freshness window → job → `failed` + alert fired.
  - `printing` in Supabase + job within freshness window → job left untouched this cycle (no double-print).
  - `printing` in Supabase + OctoPrint reports same filename actively printing → left `printing`.
- **Startup ordering:** given an overnight crash spanning 7am with a stale `printing` row for a still-running print, reconciliation runs first and the sweep does not cancel its siblings or release its printer.
- **Cancel:** TA sets `cancelled` on a mid-print job → worker issues OctoPrint stop, printer enters bed-clear gate, un-started siblings set `cancelled`, student message is "cancelled" not "failed".
- **Slicing:** a slice subprocess running does not delay the poll loop beyond its interval; `slice_failed` is set on the Submission when PrusaSlicer errors and no Plate Jobs are created.
- **Health:** a stale `worker_last_heartbeat` triggers a Discord alert; a slice exceeding the duration threshold triggers a warning.
- Prior art: the Part A state-machine and bed-clear gate tests (PRD v1.1, Testing Decisions) — same simulate-the-boundary, assert-observable-state approach.

## Out of Scope

1. Dedicated slicing machine — deferred to v2/v3; v1 slices on the worker laptop as a subprocess. The Supabase-only interface keeps this cheap.
2. Slicing concurrency queue / throttle — deferred until upload bursts actually pin the CPU.
3. Discord-bot cancel/approve (write-from-Discord) — still v2 per ADR 0003; v1 TA actions are Supabase edits.
4. Resource self-monitoring (`psutil`) — nice-to-have, lower priority than the heartbeat.
5. Filament selection — still v1-defaults-to-PLA (Part A); routing logic interaction is an open question (see Further Notes / next session).
6. `offline` printer detection mechanics — defined in CONTEXT but not yet designed; next session.

## Further Notes

### Seam sketch (for `/to-issues` and tracker publish)
The highest-value single test seam is the **reconciliation function**: it takes
(Supabase job state, OctoPrint last-job report, current time) and returns the
intended transition. Testing at this seam exercises stories 1–4, 14–17 without
real printers — feed simulated OctoPrint responses and assert the chosen
transition. The cancel flow and the slicing-failure path are two further seams;
prefer testing them at the same "decide the transition from inputs" level rather
than end-to-end. Confirm these seams before publishing issues.

### Carried-over open questions for the next session
- `slicing` claim/lifecycle details once a second slicer is real (collision, stale claim recovery).
- Filament routing: dead code in v1 or quietly active? Untested-active is a trap.
- `offline` printer status: what sets it, how it interacts with reconciliation (a job `printing` on a printer that just went `offline` — strand or wait?), and TA alerting.

### Tracker publish
No issue tracker / triage-label vocabulary was available in this session, so
this PRD is delivered as a file. To publish: run the project's tracker setup,
then post this under Part B and apply the `ready-for-agent` label.
