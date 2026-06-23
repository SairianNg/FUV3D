# CONTEXT.md — FUV 3D PrintingHub

Ubiquitous language for the FUV 3D PrintingHub system. This file is a glossary only — no implementation details, no specs.

---

## Core Entities

**Submission**
A student's request to print one or more STL files. Created the moment a student hits submit. Holds the raw STL file references — these are the student's input, owned by the Submission, not by any Plate Job. A Submission has one or more Plate Jobs created by the worker after slicing. A Submission is *finished* when all its child Plate Jobs are in a terminal state (`done`, `cancelled`, or `failed`). Finishedness is derived — computed from Plate Job states, not stored as a separate field.

A Submission also carries a small **pre-plate lifecycle status** that is *stored*, covering the window before any Plate Job exists (see Submission Pre-Plate Status). This is not a contradiction of derived completion: completion is still derived from Plate Jobs; the stored status only governs the phase *before* there are any Plate Jobs to derive from. The status is a baton — the Submission holds lifecycle state until plates exist, then hands off to the Plate Jobs and goes quiet.

**Plate Job**
A single build-plate's worth of print work, created by the worker script after running PrusaSlicer arrange on the Submission's STL files. The unit the queue assigns to printers. Holds the output G-code file reference. A Submission with parts that span multiple plates produces multiple linked Plate Jobs with sequential `sequence_number` values. Plate Jobs do not hold STL file references — those live on the Submission.

**Printer**
One of the 4 physical Prusa MK3S+ units in the makerspace, each controlled by a dedicated OctoPrint instance. A Printer has a `current_filament` field and a `status` field.

---

## Plate Job Statuses

**queued** — waiting to be assigned to a printer.

**slicing** — PrusaSlicer CLI is actively processing the STL file(s) for this plate.

**printing** — G-code has been sent to OctoPrint and the physical printer is running.

**awaiting_bed_clear** — print is physically complete; the system is waiting for the student to tap the bed-clear button before the next plate job (or another student's job) can use this printer.

**done** — bed has been cleared (or auto-released at 7am). This plate job is finished.

**flagged** — an automated check raised a concern (long print time, adhesion risk, etc.) that requires TA review before the job can proceed. The job is paused. A TA may approve it (→ `queued`) or reject it (→ `failed`).

**failed** — the job cannot proceed and will never be retried. Caused by unrecoverable errors: corrupted mesh, non-manifold geometry, slicer crash, or TA rejection of a flagged job. Distinct from `flagged` — `failed` is a dead end, `flagged` is a pause. `failed` means *something went wrong with the file or the slice*.

**cancelled** — the job was deliberately stopped or abandoned, with nothing wrong with the file itself. Two paths reach it: (1) the 7am overnight sweep cancels the un-started sibling plates of a submission whose owner never collected; (2) a TA cancels a job (queued or mid-print) by setting the status in Supabase. Terminal — the worker never picks it up again. Distinct from `failed`: a `failed` job *errored*, a `cancelled` job was *reclaimed or called off*. The student-facing message differs accordingly ("your print was cancelled", not "your print failed"). A mid-print cancel still routes the printer through the bed-clear gate — see Cancel Convergence.

---

## Submission Pre-Plate Status

A *stored* status on the Submission covering only the window between submit and Plate Jobs existing. Once plates exist, this status stops mattering and the Plate Jobs carry state. Exists because slicing happens *before* the Plate Jobs that would otherwise hold status — so the pre-plate phase has no other home.

**received** — STL files have landed in Supabase; the submission is waiting to be picked up for slicing. Student sees: "received, preparing to slice."

**slicing** — a slicing subprocess has claimed this submission and PrusaSlicer is running. Student sees: "slicing your model…"

**sliced** — slicing succeeded; Plate Jobs now exist. From here the Plate Jobs own all status and the Submission goes quiet (completion is derived from them). Student sees their plates appear.

**slice_failed** — PrusaSlicer failed (bad mesh, non-manifold geometry, slicer crash) before any Plate Job could be created. This is *where a pre-plate failure lives* — there is no Plate Job yet to mark `failed`, so the failure is carried on the Submission. Student sees: "we couldn't process this file."

---

## Printer Statuses

**available** — printer is idle and can accept a new Plate Job.

**printing** — printer is actively running a Plate Job.

**reserved** — printer is between linked Plate Jobs from the same Submission (current plate is in `awaiting_bed_clear`). No other Submission's Plate Jobs may be assigned to a reserved printer.

**offline** — OctoPrint instance is unreachable. Worker script does not assign jobs to offline printers.

---

## Key Concepts

**Bed-Clear Gate**
The mechanism that prevents a second Plate Job (or another student's job) from starting on a printer whose bed still has a finished print on it. Enforced by the `awaiting_bed_clear` Plate Job status and the `reserved` Printer status together.

**Bed-Clear Grace Window**
The configurable period (default 8 minutes, ceiling 10) after a Plate Job enters `awaiting_bed_clear` during which only the submission owner (identified by their Fulbright email) may tap the bed-clear button. After the grace expires, the button opens to anyone physically present. This is **first-dibs priority, not a collection guarantee** — it gives the owner a fair shot in the contested moment after a print finishes, and bounds how long a mass-completion can deadlock the farm. It does not promise the printer waits for the owner. Marked by the `awaiting_bed_clear_since` timestamp (set at `PrintDone`), which also drives the 2-hour TA alert threshold. Printer reuse is gated solely by the bed-clear tap, never by bed temperature.

**Bed-Clear Event**
The act of tapping the bed-clear button on the student app. Transitions the current Plate Job to `done`. If tapped by the submission owner during the grace window, the printer stays `reserved` for the next plate in the same submission. If tapped by anyone after the grace expires, the printer is released to `available` for the general queue. Also triggered automatically at 7am for overnight stuck jobs.

**Operating Window**
The hours during which new Plate Jobs may be submitted and started: 7am–11pm. Active prints that run past 11pm are never interrupted. Plate Jobs in `awaiting_bed_clear` at 7am are auto-released and their printers returned to `available`.

**Derived Completion**
A Submission is *finished* when every one of its Plate Jobs is in a terminal state — `done`, `cancelled`, or `failed`. This is not stored as a field; it is computed on read. Note the wording changed from an earlier "all Plate Jobs `done`" rule: a submission with a collected first plate and two cancelled siblings (`[done, cancelled, cancelled]`) is genuinely finished even though not all plates are `done`. "Finished" means *nothing left for the worker to act on*, not *everything succeeded*.

**Filament Routing**
The worker script assigns Plate Jobs only to printers whose `current_filament` matches the Submission's required filament type. `current_filament` is best-effort — physical spool swaps without software updates cause silent drift, accepted as an operational reality.

**Cancel Convergence**
A normal print finish and a mid-print cancel converge on the same printer-side path: both leave physical plastic on the bed, so both route the printer through the bed-clear gate (`awaiting_bed_clear` → tap → `available`). The printer does not have a `cancelled` status and never will — "cancelled" is a Plate Job lifecycle state, not a printer state. On a cancel, two different records change to two different things: the *Plate Job* goes to terminal `cancelled`, while the *Printer* goes to the bed-clear gate and then `available`. Cancelling one plate of a multi-plate submission also cancels that submission's remaining un-started sibling plates — otherwise a later plate would print after its project was called off.

**Single Writer to Hardware**
Exactly one component — the worker script — issues commands to printers (via the OctoPrint API). Exactly one place records intent — Supabase. All TA and student actions are writes to *Supabase*, never to a printer. The worker reads intent from Supabase and propagates it *downward* to the hardware; it reads hardware state from OctoPrint and propagates it *upward* to Supabase. Any tool that talks to a printer directly (FDM Monster's stop button, an OctoPrint UI, PrusaLink) is a *reader* only — using it to change state desyncs Supabase from reality ("split-brain"). The mental test: replace the tool's name with "a TA's eyeballs." Eyeballs only watch; they never *tell* a printer what to do.

**Hardware State is Polled, Not Pushed**
The worker learns printer state (printing, done, stopped, offline) by *polling* each OctoPrint on its loop — the same loop that polls Supabase for queued jobs — never by receiving a webhook/event push from OctoPrint. Rationale: the makerspace network is unreliable (the documented reason this project exists), and a pushed event is fire-and-forget — a single dropped push silently strands a job in `printing` forever with no error. Polling is self-healing: a missed cycle is recovered by the next one, so a finished print is noticed seconds late rather than never.

**Reconciliation**
The audit the worker runs at the start of every poll cycle, *before* assigning new work, to heal divergence between what Supabase believes and what OctoPrint physically reports. The worker does not trust its own past writes on wake-up (it may have crashed mid-action), so it reads ground truth and converges the database to match. The pass is *idempotent* — running it repeatedly always reaches the same correct state. The distinguishing question it asks OctoPrint is "what did you last finish?" (last-job filename + completion %), not "are you printing?" — because the latter is ambiguous between the two crash moments below.

**Stranded Job (Crash Moment 1)**
A Plate Job that Supabase marks `printing` but which never actually started — the worker crashed after writing `printing` to Supabase but before sending G-code to OctoPrint, so the bed is empty. Reconciliation detects this (OctoPrint idle, no matching last-job filename, job not too fresh) and resolves it by setting the job `failed` and firing a Discord alert. Deliberately made *loud*, never left silently `printing`.

**Recovered Completion (Crash Moment 2)**
A Plate Job that Supabase marks `printing` and which actually finished while the worker was dead — the print ran correctly, the worker crashed for unrelated reasons, and the print completed before the worker restarted. A finished part is on the bed. Reconciliation detects this (OctoPrint idle, last-job filename matches this job at 100%) and resolves it by advancing the job to `awaiting_bed_clear`, exactly as a normally-observed completion would. Distinct from a Stranded Job despite the identical Supabase status — the filename match is what tells them apart.

**G-code Filename Convention**
G-code is uploaded to OctoPrint named `platejob_<uuid>.gcode`, encoding the Plate Job ID. Load-bearing for Reconciliation: it lets the worker confirm a finished print belongs to *this* job and not a stale earlier print on the same printer.

**Non-Blocking Slicing**
Slicing (PrusaSlicer arrange + slice to G-code) runs as a *separate subprocess*, never inline in the poll loop. The loop spawns it and returns to polling, checking for completion on later cycles. This keeps reconciliation and assignment responsive even while a large model is slicing. The slicing unit communicates *only* through Supabase (reads STLs, writes G-code + Plate Jobs) — never via a local channel to the worker — which is what makes it relocatable to another machine without any model change.

**Worker Heartbeat**
A `worker_last_heartbeat` timestamp the worker writes to Supabase every poll cycle. An external check alerts Discord if it goes stale (>~2 min), catching any freeze cause (slice overload, crash, network death, locked laptop). Safety-critical, not cosmetic: while the worker is down, Reconciliation stops, so active prints can strand undetected — the heartbeat is the only signal that surfaces that.
