# ADR 0004: Bed-Clear Grace Window and Public Fallback

**Date:** June 2026
**Status:** Decided (supersedes v1 "exclusive window" framing)

## Context

When a Plate Job finishes printing, the bed must be physically cleared before
the printer can take the next job. The system must decide who may tap the
bed-clear button, and when.

The original framing called this a 10-minute "exclusive collection window" —
time granted to the owner to collect their print. Two problems surfaced:

1. **The trigger is a machine event, not a human one.** `awaiting_bed_clear`
   begins at OctoPrint's `PrintDone` (G-code stream ended) — while the part is
   still hot and the owner is likely still in class. A wall-clock window
   measured from `PrintDone` does not describe a real collection window; the
   owner never witnessed the start of it.

2. **Physical-readiness signals don't help.** A bed-temperature gate was
   considered (open to public once the bed cools by 20°C / below a threshold).
   Rejected — see below. Temperature is anti-correlated with throughput and
   collapses into a short flat timer anyway.

The deeper realisation: **printers are fungible.** With 4 printers, a student
who urgently needs to print does not need *this specific* printer — they use
another, or pull their filament and move. Contention over one printer is only
real when it is the last free one. The grace window is therefore **low-stakes**
in the common case, and its real job is not protecting individuals but
**bounding how long a mass-completion can deadlock the whole farm.**

## Decision

A **flat grace window of 8 minutes** (configurable env var, ceiling 10) is
granted to the submitting student when their Plate Job enters
`awaiting_bed_clear`:

- **During grace:** only the submitting student's session may tap bed-clear
  (gated by Fulbright email on the status page).
- **After grace:** the button is public — any student present may tap it.
- Whoever taps it frees the printer; the **tap is the only signal that releases
  the printer for reuse.** Temperature plays no role anywhere.

This is a **first-dibs grace**, not a collection guarantee. The owner gets
priority in the brief contested moment after a print finishes; they do not get
a promise that the printer waits for them.

The single `awaiting_bed_clear_since` timestamp (set at `PrintDone`) drives all
three behaviours, all honestly measured from "the machine finished":
1. `now() - awaiting_bed_clear_since > grace` → open to everyone
2. `now() - awaiting_bed_clear_since > 2 hours` → Discord TA alert

## Alternatives Considered

**Start the window at first owner page-load ("first owner contact")** —
rejected. Makes printer scheduling depend on frontend page-loads, and a student
who never opens the status page holds the printer in owner-exclusive limbo
until the 2-hour alert.

**Bed-temperature gate (open to public once bed drops 20°C / below threshold)**
— rejected. (a) Anti-correlated with throughput: a cold bed means the printer
is *ready to reuse*, so gating *release* on cooling makes the printer sit idle
longer exactly when the queue is waiting. (b) A fixed 20° delta is just "~2
minutes elapsed" in disguise — PETG 90→70 cools in ~1.5–3 min, PLA 60→40 in
~2–4 min — so it collapses into a short flat timer while requiring an
OctoPrint temp-polling pathway to implement. (c) MK3S+ prints fine onto a warm
bed (start-G-code reheats), so temperature is not a reuse blocker in the first
place.

**Indefinite owner exclusivity** — rejected. Causes printer starvation; under
mass-completion (e.g. a class ending at 5pm) it can deadlock all 4 printers.

**No grace at all (pure FIFO next-dibs)** — viable, and nearly chosen given
fungibility. Kept a short grace only to bound the mass-completion deadlock and
give the email-notified owner a fair shot. If real-world use shows owners
rarely return within 8 minutes, delete this ADR and go pure FIFO.

## Consequences

- `Plate Job` keeps the `awaiting_bed_clear_since` timestamp column, set at
  `PrintDone`.
- Status page frontend checks `awaiting_bed_clear_since` to show a locked
  (owner-only) or public bed-clear button.
- Grace duration is a configurable env var (default 8 min, ceiling 10).
- Worker assignment logic is unchanged — it waits for the `bed_cleared` event
  regardless of who sends it. No temperature polling added.
- **Known edge — mass completion:** when all 4 printers sit in
  `awaiting_bed_clear` with absent owners, fungibility gives nothing and the
  farm is blocked until grace windows expire. This bounds the max farm-wide
  block to the grace duration, which is why the window is kept short (≤10 min).
- Getting the exact number right is **not** worth a collection-timing study —
  the cost of being wrong is "a student walks a few metres to another printer."
