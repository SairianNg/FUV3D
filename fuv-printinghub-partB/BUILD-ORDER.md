# BUILD ORDER — FUV PrintingHub Part B (Worker, Reconciliation, Cancel, Slicing, Health)

A plain build sequence for a 2-person, docs-based workflow. Build top to bottom.
Each item says what it is, what "done" looks like, and which PRD/ADR to read
before starting. No tracker, no labels — just tick the boxes.

Source of truth: `PRD-PartB-worker-and-slicing.md` + ADRs 0001–0008 + `CONTEXT.md`.

---

## 1. Slicing pipeline + Submission pre-plate status
**Read first:** ADR 0008, CONTEXT (Submission Pre-Plate Status, Non-Blocking Slicing)
**What it is:** The spine everything hangs off. A student submits STLs → the
Submission gets status `received` → the worker spawns PrusaSlicer as a *separate
subprocess* (the poll loop keeps running, never blocks) → on success it creates
the Plate Jobs and sets `sliced`; on failure it sets `slice_failed`. The student
status page shows received / slicing / ready / couldn't-slice. G-code is saved
named `platejob_<uuid>.gcode`. Slicing talks ONLY to Supabase.
**Done when:**
- [ ] A submission moves received → slicing → sliced and Plate Jobs appear.
- [ ] A bad-mesh file ends as `slice_failed` with a clear student message, no Plate Jobs created.
- [ ] A large slice does not freeze the poll loop (loop keeps ticking during the slice).
- [ ] The slicing code reads/writes only Supabase (no local hand-off to the worker).
**Covers:** stories 5, 6, 18, 19.

---

## 2. Poll loop, healthy path (reconcile → sweep slot → assign)
**Read first:** ADR 0005 (polling not webhooks), ADR 0007 (loop ordering)
**What it is:** The worker loop in its correct shape, healthy cases only. Every
cycle: reconcile first, then the 7am-sweep slot (wired in step 5), then assign
`queued` jobs. It learns printer state by *polling* OctoPrint, never webhooks.
On assignment it stamps `printing_started_at`. Healthy reconciliation only:
printer printing-and-filename-matches → leave alone; printer done-and-matches →
move job to `awaiting_bed_clear`. Respects 7am–11pm (no new jobs outside hours,
never interrupts a running print).
**Done when:**
- [ ] A queued job with all earlier siblings done gets assigned and starts printing.
- [ ] A finished print (worker alive) moves to `awaiting_bed_clear`.
- [ ] No new job starts outside 7am–11pm; a print already running is never cut off.
- [ ] State comes from polling OctoPrint; there is no webhook receiver.
**Covers:** stories 14, 20, and the happy half of 1–2.

---

## 3. Crash recovery — stranded jobs (never started)
**Read first:** ADR 0007 (Crash Moment 1, strand-and-surface bias)
**What it is:** Handle the case where the worker died after marking a job
`printing` but before sending G-code — the bed is empty, the database lies. On
restart, reconciliation detects this (OctoPrint idle, no matching last-job
filename, job past the freshness window) and sets the job `failed` + fires a
Discord alert. Never leaves it silently `printing`. Uses the `printing_started_at`
freshness guard to skip jobs too fresh to judge (prevents acting mid-startup).
**Done when:**
- [ ] A simulated "marked printing, never sent" job is detected on the next cycle, set `failed`, and a Discord alert fires.
- [ ] A job only seconds into `printing` is left untouched this cycle (freshness skip).
**Covers:** stories 3, 16, 17, and the strand half of 1.

---

## 4. Crash recovery — finished while worker was dead
**Read first:** ADR 0007 (Crash Moment 2, filename match)
**What it is:** The opposite case, same observable symptom. The print really ran
and finished while the worker was down; OctoPrint is idle because it's *done*,
and a finished part is on the bed. Reconciliation detects this (OctoPrint idle,
last-job filename MATCHES this job at 100%) and advances it to
`awaiting_bed_clear` — exactly as a normally-observed completion would. The
filename match is what tells this apart from a strand (step 3).
**Done when:**
- [ ] A simulated "finished while worker dead, filename matches at 100%" job moves to `awaiting_bed_clear`, not `failed`.
- [ ] A strand (step 3) and a recovered completion (this step) with the same Supabase status are correctly told apart by the filename match.
**Covers:** stories 2, 15, and the recovery half of 1.

> Steps 3 and 4 were split from one larger "crash recovery" piece so each is a
> finishable sitting. They share the same reconciliation function — build 3
> first (it establishes the freshness guard and the OctoPrint last-job read),
> then 4 adds the match-and-advance branch.

---

## 5. 7am sweep + startup ordering
**Read first:** ADR 0001 (sweep + ordering), ADR 0002 (reserved FK atomicity)
**What it is:** Fill the sweep slot from step 2. At 7am the worker marks
overnight `awaiting_bed_clear` jobs `done`, cancels their un-started sibling
plates (`cancelled`), and releases each printer to `available` while nulling
`reserved_for_submission_id` in the same write. Critically: on a restart that
spans 7am, reconciliation (steps 3–4) runs BEFORE the sweep, so the sweep never
acts on stale status (e.g. cancelling siblings of a print that's still running).
**Done when:**
- [x] Overnight stuck plate → `done`, its un-started siblings → `cancelled`, printer → `available` with FK nulled atomically, Discord posts which beds need clearing.
- [x] On a restart spanning 7am with a still-running print, reconcile runs first and the sweep leaves that print and its siblings alone.
**Covers:** story 13.
**Build after:** step 4 (sweep depends on reconciliation being trustworthy first).

---

## 6. TA cancel + `cancelled` status
**Read first:** ADR 0006 (cancel flow), ADR 0005 (single writer)
**What it is:** A TA cancels by setting a job to `cancelled` in Supabase — never
by touching a printer directly. The worker sees it, stops OctoPrint if the job
is mid-print, routes the printer through the bed-clear gate (there's plastic on
the bed), and cancels any un-started sibling plates. The student sees
"cancelled", not "failed".
**Done when:**
- [x] Setting a mid-print job `cancelled` in Supabase → worker stops OctoPrint, printer enters bed-clear gate, un-started siblings → `cancelled`.
- [x] Student message reads "cancelled", distinct from "failed".
- [x] Cancelling never happens via FDM Monster / OctoPrint UI / PrusaLink — only via the Supabase row.
**Covers:** stories 7, 8, 9.
**Build after:** step 4 (the worker→OctoPrint stop path is proven by recovery first, so cancel is smoother — your call to order it here).

---

## 7. Worker health monitoring
**Read first:** ADR 0008 (health levers)
**What it is:** Make a struggling worker visible before printers strand. The
worker writes `worker_last_heartbeat` every cycle; a lightweight external check
alerts Discord if it goes stale (>~2 min). A slice running longer than a
threshold (~3 min) fires a Discord warning. (CPU/memory self-monitoring is
deferred — nice-to-have.)
**Done when:**
- [x] A stopped/frozen worker (stale heartbeat) triggers a Discord alert within ~2 min.
- [x] A slice exceeding the duration threshold triggers a Discord warning naming the submission.
**Covers:** stories 10, 11, 12.
**Build after:** step 2 (heartbeat is written inside the loop).

---

## Suggested order
1 → 2 → 3 → 4 → 5 → 6 → 7.
Steps 6 and 7 can be done any time after their "build after" note is satisfied
(6 after 4, 7 after 2) — slot them wherever convenient.

## Deferred (NOT v1)
- Second slicing machine on the school PC (the architecture already allows it for free — ADR 0008). v2/v3.
- Slicing concurrency throttle — only when upload bursts actually pin the CPU.
- Discord-bot cancel/approve buttons — v2 (ADR 0003); v1 cancel is a Supabase edit.
- CPU/memory resource self-monitoring — nice-to-have.

## Open questions to resolve before/while building
- Filament routing: the model has `filament_type` + routing logic but v1 defaults to PLA — is that routing code dead or quietly active? Decide and either disable or test it (untested-active code is a trap).
- `offline` printer status: nothing currently sets it. What detects an unreachable OctoPrint, and what should reconciliation do with a job `printing` on a printer that just went `offline` — strand or wait? Plus TA alerting.
