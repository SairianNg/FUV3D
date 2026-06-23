# ADR 0008: Slicing Architecture, Worker Health Monitoring, and Relocatable Slicing

**Date:** June 2026
**Status:** Decided (v1), with a documented v2/v3 path

## Context

Plate Jobs do not arrive pre-formed. A submission's STL files must be run
through PrusaSlicer (`arrange` to determine plate count, then slice each plate to
G-code) before any Plate Job can exist. Slicing is heavy, bursty CPU work —
seconds to minutes for a large model.

The worker is a single live process on one makerspace laptop, and its poll loop
must stay responsive (~10s) to reconcile and assign. If the loop calls
PrusaSlicer inline, a single large slice blocks reconciliation and assignment
for the duration — a 90-second slice turns the 10-second loop into a 90-second
loop, and on a true freeze (stress-test model, CPU pinned) reconciliation stops
entirely, which can silently strand active prints (ADR 0007).

The makerspace has a spare school PC that could take over slicing, but the team
wants to ship v1 on the one laptop and defer the second machine.

## Decision

### Slicing runs as a non-blocking subprocess (v1)

The poll loop does not slice inline. It spawns PrusaSlicer as a separate
subprocess and returns immediately to polling. Each cycle it checks "have any
slices finished?" rather than doing the slicing itself. The loop never blocks;
a heavy slice makes the laptop *slower* but never *frozen* from the loop's
perspective — reconciliation and assignment keep ticking. A slicing queue with
a concurrency cap (N=1–2 concurrent slices) is a small, deferred addition for
when upload bursts (a class ending, everyone submitting at once) pin the CPU.

### Slicing communicates ONLY through Supabase

The slicing subprocess reads STLs from Supabase and writes G-code + Plate Job
rows back to Supabase. It must **not** hand off to the worker by any local-only
channel (shared folder, direct function call, local socket). This is the
load-bearing constraint: it is what makes slicing *relocatable* (below). A v1
shortcut that couples the slicer to the worker's machine destroys the v2 path.

### Relocatable to another machine (v2/v3 path, deferred)

Because slicing talks only to Supabase, moving it to the school PC requires
**no model, worker, or student-facing change.** The school PC runs the same
slicing loop, pointed at the same Supabase, outbound-only (no inbound address,
no port-forwarding — inheriting the exact cloud-relay property that the whole
project depends on, ADR 0005). The two machines never talk to each other; they
coordinate purely through shared Supabase state.

The one new mechanism a second slicer needs is a **claim**: when a slicer picks
up a submission to slice, it atomically stamps `claimed_by` /
`slicing_started_at` in the same write, and other slicers filter out claimed
work — preventing double-slicing. Same atomic-claim shape as the printer
reservation FK (ADR 0002) and the reconciliation elapsed-time guard (ADR 0007).

### Worker health must be visible to TAs

A frozen or struggling worker is safety-critical, not just a convenience
problem: while the worker is down, reconciliation stops, so active prints can
strand undetected. Three levers, routed to the existing Discord webhook:

1. **Heartbeat (build regardless).** The worker writes `worker_last_heartbeat`
   to Supabase every poll cycle. A lightweight external check (Supabase
   scheduled function) alerts Discord if the heartbeat is stale (>~2 min). This
   single mechanism catches *every* freeze cause — slice overload, crash, Wi-Fi
   death, locked laptop — and is the only thing standing between "froze at 2pm"
   and "four printers stranded until someone notices at 5pm."
2. **Slice-duration alert.** A slice exceeding a threshold (~3 min) fires a
   Discord warning naming the submission — surfaces the *cause* (huge file / CPU
   overload) before it becomes a freeze.
3. **Resource self-monitoring (nice-to-have).** The worker reads its own
   CPU/memory (e.g. `psutil`) and warns on sustained ~100% CPU. Catches
   "sluggish but not frozen." Lower priority; the heartbeat covers most value.

## Alternatives Considered

**Inline slicing in the poll loop** — rejected. A single large slice blocks
reconciliation and assignment; a stress-test model freezes the loop.

**Dedicated slicing machine in v1** — deferred. Cleanest separation but a second
machine to maintain against a $0 budget. The Supabase-only interface keeps this
a cheap future move rather than a redesign, so there is no cost to deferring.

**Local hand-off from slicer to worker (shared folder / direct call)** —
rejected. Couples slicing to the worker's machine and destroys relocatability.

## Consequences

- The worker spawns slicing as a subprocess and polls for completion; it never
  blocks on PrusaSlicer.
- The slicing module's only I/O is Supabase (read STLs, write G-code + Plate
  Jobs) — enforced as an invariant, because it is what keeps the school-PC path
  free.
- New fields: `worker_last_heartbeat` (worker-level), and on the slicing unit a
  `claimed_by` / `slicing_started_at` for when a second slicer is added.
- A heartbeat staleness check + Discord alert is part of v1, framed to TAs as
  safety-critical monitoring, not optional.
- Moving slicing to the school PC in v2/v3 is a deployment change (run the same
  module elsewhere + add the claim), not an architecture change.
