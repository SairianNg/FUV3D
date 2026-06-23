# PRD: FUV 3D PrintingHub — Data Model & State Machine
**Version:** 1.1  
**Date:** June 2026  
**Author:** Fulbright University Vietnam Makerspace TA  
**Status:** Ready for Development  
**Scope:** Part A — Data Model & State Machine (refined from v1.0 via grilling session)

---

## Problem Statement

Fulbright University Vietnam's makerspace runs 4 Prusa MK3S+ 3D printers, but the current workflow places excessive manual burden on Teaching Assistants. TAs are repeatedly re-teaching PrusaSlicer to every student on every visit, physically shuttling SD cards between computers and printers (which are lost, stolen, or corrupted with no warning), and acting as the de facto queue arbiter when multiple students want to print simultaneously.

A previous attempt to fix this with OctoPrint failed for three compounding reasons: the custom UI was poorly designed and unmaintained, the mDNS-based addressing broke silently under campus Wi-Fi load due to multicast rate-limiting, and there was no queue layer. Replacing the old system requires solving all three failures simultaneously.

---

## Solution

FUV 3D PrintingHub is a self-serve 3D print submission and queue management system. The data model and state machine described here are the spine of the entire system — every other component (worker script, student app, notifications) reads and writes to this model.

---

## User Stories

### Student — Submission & Status

1. As a student, I want to submit a print job from any network, so that I am not blocked by campus network restrictions.
2. As a student, I want to upload multiple STL files at once, so that I do not have to submit each part individually.
3. As a student, I want all my plates grouped under one submission on the status page, so that my project appears as one thing rather than confusingly separate jobs.
4. As a student, I want to look up my submission status by typing my Fulbright email on the status page, so that I do not need an account or password.
5. As a student, I want to tap a bed-clear button when I collect my finished plate, so that the next plate in my project starts automatically.
6. As a student, I want a short first-dibs grace (default 8 minutes) on my bed-clear button after my plate finishes, so that I have priority to clear my own print in the contested moment right after it finishes.
7. As a student who did not return within the grace window, I want another student to be able to clear my bed on my behalf, so that the printer is not stuck indefinitely (printers are fungible — anyone waiting can use another, and the grace window mainly bounds how long a mass-completion can block the farm).
8. As a student with a multi-plate project, I want my plates to print sequentially on the same printer, so that material consistency is guaranteed across my project.

### Student — Failure & Flags

9. As a student, I want to be told immediately if my file cannot be processed, so that I know what went wrong.
10. As a student, I want to be told if my job was flagged for TA review, so that I know my job is paused and why.
11. As a student, I want a clear distinction between a job that failed permanently and one that is paused for review, so that I know whether to resubmit or wait.

### TA / Admin — Queue Management

12. As a TA, I want to resolve a flagged job by editing the Plate Job status directly in Supabase dashboard, so that I can approve or reject it without a custom UI.
13. As a TA, I want to tap the bed-clear button on the student app just like a student, so that I can unblock a stuck printer without needing a separate tool.
14. As a TA, I want to receive a Discord alert at 7am listing printers that need physical bed clearing, so that I can clear them before the morning queue starts.
15. As a TA, I want the system to automatically release overnight stuck bed-clears at 7am, so that the morning queue is not blocked by last night's uncollected prints.

### System — Queue & Assignment

16. As the system, I want to assign Plate Jobs to printers (not Submissions), so that multi-plate projects do not block the entire queue.
17. As the system, I want to only make a Plate Job eligible for assignment when all lower sequence-number siblings are done, so that plates always print in order.
18. As the system, I want to lock a printer to a Submission's remaining Plate Jobs after the first plate is assigned, so that no other Submission's jobs can use that printer between plates.
19. As the system, I want to release a printer reservation atomically when the final plate is done and bed cleared, so that the printer cleanly re-enters the available pool.
20. As the system, I want to stop accepting new submissions outside 7am–11pm, so that no jobs are queued when the makerspace is unstaffed.
21. As the system, I want to never interrupt an active print that runs past 11pm, so that in-progress jobs always complete regardless of the time window.

---

## Implementation Decisions

### Data Model

```
Submission
  id: uuid
  student_email: text
  stl_file_refs: text[]        ← raw STL files uploaded by student; owned by Submission
  filament_type: PLA | PETG
  status: received | slicing | sliced | slice_failed   ← pre-plate lifecycle only; governs the window before Plate Jobs exist (ADR 0008). Completion stays derived from Plate Jobs.
  claimed_by: text | null      ← which slicer claimed this for slicing; null until claimed (enables a second slicing machine in v2/v3)
  slicing_started_at: timestamp | null
  created_at: timestamp

Plate Job
  id: uuid
  submission_id: uuid           ← FK to Submission
  sequence_number: integer      ← 1-based ordering within Submission
  assigned_printer_id: uuid | null
  gcode_file_ref: text | null   ← populated after slicing; no STL refs here
  status: queued | slicing | printing | awaiting_bed_clear | done | flagged | failed | cancelled
  awaiting_bed_clear_since: timestamp | null
  printing_started_at: timestamp | null  ← stamped when job → printing; drives the reconciliation elapsed-time guard (ADR 0007)
  created_at: timestamp

Printer
  id: uuid
  status: available | printing | reserved | offline
  current_filament: PLA | PETG
  reserved_for_submission_id: uuid | null   ← FK to Submission; null when not reserved
```

### STL Files Belong to the Submission, Not Plate Jobs

STL files are the student's raw input. They are attached to the Submission record at the moment the student hits submit. Plate Jobs are the worker's output after running PrusaSlicer arrange — they hold only the generated G-code reference. This eliminates the chicken-and-egg problem of needing Plate Jobs to exist before slicing has determined how many are needed.

### All Plate Jobs Created Upfront at Submission Time

When a student submits, the worker runs PrusaSlicer arrange immediately and creates all Plate Jobs at once — even if 3 plates are needed, all 3 are created with status `queued`. Sequential enforcement is handled by the eligibility rule, not by deferred creation. This allows students to see their full plate count immediately on the status page.

### Plate Job Eligibility Rule

A Plate Job is eligible for printer assignment only when all Plate Jobs in the same Submission with a lower `sequence_number` have status `done`. The worker's assignment query enforces this — it never picks up a Plate Job whose earlier siblings are not yet done.

### Submission Completion is Derived State

"Submission finished" is not stored as a field. It is computed on read: a Submission is finished when every child Plate Job is in a terminal state (`done`, `cancelled`, or `failed`). This eliminates the risk of a stored status field drifting out of sync with the actual Plate Job states. Note this is broader than an earlier "all plates `done`" rule — a submission with one collected plate and two cancelled siblings (`[done, cancelled, cancelled]`) is finished, because nothing remains for the worker to act on.

### Printer Status is a Clean Enum with Separate FK

`Printer.status` is a four-value enum: `available`, `printing`, `reserved`, `offline`. The submission that owns a reservation is stored in a separate nullable FK column `reserved_for_submission_id`. This column is set to null atomically when the printer transitions away from `reserved`. No string parsing required anywhere in the worker script.

### `flagged` vs `failed` vs `cancelled` are Distinct Statuses

- `flagged` — automated check raised a concern (long print time, adhesion risk). Job is paused. TA reviews via Discord notification and either approves (→ `queued`) or rejects (→ `failed`) by editing Supabase directly.
- `failed` — permanent dead end caused by an *error*: unrecoverable slicer errors (corrupted mesh, non-manifold geometry) or TA rejection. Worker never touches a `failed` job again.
- `cancelled` — permanent terminal state for a job that was *called off or reclaimed*, not errored. Reached by the 7am overnight sweep (un-started siblings of an abandoned submission) or by a TA cancel. The student message is "cancelled", not "failed". See ADR 0006.

These are separate statuses, not variants of a single status distinguished by a `reason` field. The worker's behavior differs fundamentally between them.

### TA Cancel and the Single-Writer Rule

A TA cancels a job (queued or mid-print) by setting its status to `cancelled` in Supabase — never by stopping the printer through FDM Monster, an OctoPrint UI, or PrusaLink. The worker is the only component that commands printers; on seeing a `cancelled` mid-print job it issues the stop to OctoPrint, routes the printer through the bed-clear gate (dirty bed), and cancels any un-started sibling plates. Hardware state is *polled* from OctoPrint on the worker loop, never received as a pushed webhook — a dropped push over the unreliable campus network would silently strand a job. See ADR 0005 (single writer + polling) and ADR 0006 (cancel flow).

### Worker Reconciliation on Restart

The worker is the only live component; it runs on an unreliable laptop/network and will crash mid-action. On every wake-up it runs a reconciliation pass *before* assigning new work, auditing every Supabase `printing` job against OctoPrint ground truth. A crash during assignment (job marked `printing`, G-code never sent — empty bed) and a crash during a real print (print finished while the worker was dead — finished part on bed) produce the *same* observable state (`printing` + idle printer) but need opposite actions (throw away vs advance to `awaiting_bed_clear`). The worker distinguishes them by asking OctoPrint "what did you last finish?" (filename + completion %) rather than "are you printing?", matched against a Plate-Job-ID-encoded G-code filename (`platejob_<uuid>.gcode`), with a `printing_started_at` elapsed-time guard to skip jobs too fresh to judge (closing the double-print race). When genuinely ambiguous, the worker biases toward `failed` + Discord alert (strand-and-surface) over silent retry. See ADR 0007.

### G-code Filename Convention

G-code uploaded to OctoPrint is named to encode the Plate Job ID — `platejob_<uuid>.gcode`. This is load-bearing for reconciliation: it lets the worker confirm that a job OctoPrint reports as finished is *this* job and not a stale earlier print on the same printer.

### Bed-Clear Grace Window

When a Plate Job enters `awaiting_bed_clear`, the submitting student has a short first-dibs grace window (default 8 minutes, ceiling 10) to tap bed-clear (gated by their email on the status page lookup). After the grace expires, the button becomes public — any student present can tap it. `awaiting_bed_clear_since` (stamped at `PrintDone`) drives both the grace gate and the 2-hour TA alert threshold.

This is **first-dibs priority, not a collection guarantee** — it gives the owner a fair shot in the contested moment after a print finishes; it does not promise the printer waits for them. Because printers are fungible (a student needing a printer uses any free one), the window is low-stakes; its real job is bounding how long a mass-completion (e.g. a class ending) can deadlock the farm, which is why it is kept short. Bed-temperature is never a factor — reuse is gated solely by the bed-clear tap. See ADR 0004.

### Overnight Bed-Clear Auto-Release

At 7am, the worker script scans for Plate Jobs stuck in `awaiting_bed_clear` from the previous night, transitions them to `done`, releases their printers to `available`, and posts a Discord alert listing which printers need physical clearing. TAs are expected to clear those beds before the first job of the day starts.

### Operating Window

New submissions and new Plate Job assignments are blocked outside 7am–11pm. Active prints that run past 11pm are never interrupted. The operating window is enforced by the worker script's poll loop (stops pulling `queued` jobs at 11pm, resumes at 7am) and by a submission-time check on the frontend and/or a Supabase Edge Function.

### Status Page — Email Lookup

Students look up their submission status by typing their Fulbright email on the status page. No account, no token, no password. All submissions associated with that email are shown. This is accepted as low-risk for v1 given the closed makerspace context.

### Flagged Job Resolution — v1

TAs resolve flagged jobs by directly editing the Plate Job record in the Supabase dashboard. The worker script picks up the status change on its next poll cycle. Flagged jobs are expected to be rare enough that manual dashboard edits are an acceptable resolution path. A Discord bot that allows TA approval/rejection via reaction is planned for v2.

### Configurable Thresholds

All time-based thresholds are environment variables, not hardcoded:
- Print time soft-flag threshold (default: 8 hours)
- File size hard-reject threshold (default: 50MB)
- Bed-clear grace window (default: 8 minutes, ceiling 10)
- Bed-clear stuck TA alert threshold (default: 2 hours)
- Worker poll interval (default: 10 seconds)

---

## Testing Decisions

Tests verify observable external behavior — what the system does as seen from outside — not internal implementation. The state machine transitions are the primary test surface.

### State Machine — Unit Tests
- Given a Plate Job in `queued` with all lower-sequence siblings `done`, the worker assigns it on the next poll
- Given a Plate Job in `queued` with a sibling in `printing`, the worker does not assign it
- Given a slicer error, Plate Job transitions to `failed` (not `flagged`)
- Given a policy check failure (print time exceeded), Plate Job transitions to `flagged` (not `failed`)
- Given a `flagged` Plate Job manually set to `queued` in Supabase, the worker picks it up on the next poll cycle
- Given a printer in `reserved` status, the worker does not assign it to any other Submission's Plate Jobs

### Bed-Clear Gate — Integration Tests
- Given `awaiting_bed_clear_since` is within the grace window, only the submitting student's email can trigger bed-clear
- Given `awaiting_bed_clear_since` is past the grace window, any student email can trigger bed-clear
- Given bed-clear triggered on the last Plate Job of a Submission, printer status transitions to `available` and `reserved_for_submission_id` is set to null

### Operating Window — Integration Tests
- Given a submission attempt at 11:30pm, the system rejects it
- Given an active print at 11pm, the worker does not interrupt it
- Given Plate Jobs in `awaiting_bed_clear` at 7am startup, the worker auto-releases them and posts Discord alert

---

## Out of Scope

1. **Submission *completion* as a stored field** — completion is derived on read from Plate Job states, never stored. (Note: the Submission *does* carry a small stored pre-plate lifecycle status — `received/slicing/sliced/slice_failed` — for the window before Plate Jobs exist, per ADR 0008. That is not the same thing as completion; completion stays derived.)
2. **Priority tiers or per-user queue jumping** — FIFO with the bed-clear grace window is sufficient for v1
3. **Discord bot for flagged job resolution** — planned v2; v1 uses Supabase dashboard
4. **Flagged job approve/reject UI** — deferred; v1 resolution is manual Supabase edit
5. **Student filament selection** — all v1 submissions default to PLA
6. **Parallel plate printing across multiple printers** — blocked until filament selection ships
7. **IP-based access restriction** — rejected; reintroduces network dependency the cloud-relay pattern eliminates
8. **Student account / password auth** — email lookup on status page is sufficient for v1

---

## Further Notes

### On `awaiting_bed_clear_since` Doing Double Duty
This single timestamp field drives two distinct behaviors: the first-dibs grace gate (default 8 min) and the 2-hour TA alert. Both thresholds are configurable independently. This is intentional — fewer columns, same information.

### On the Exclusivity Gate Implementation
The frontend status page checks `awaiting_bed_clear_since` against the current time to decide whether to show a locked bed-clear button (only for the submitting email) or an open one (any email). The worker script does not enforce this — it accepts any `bed_cleared` event regardless of who sent it. Enforcement is frontend-only, which is acceptable given the low-stakes makerspace context.

### On FIFO as the Queue Ordering Rule
Plate Jobs are assigned in FIFO order by `created_at` within the eligible set. No other priority mechanism exists in v1. TAs can manually reorder by editing Supabase directly in exceptional cases.

### On the 7am Auto-Release
The worker script's startup routine at 7am runs the overnight bed-clear scan before resuming normal polling. This means the first poll cycle of the day always starts with a clean slate of printer availability.
