# ADR 0005: Single Writer to Hardware, and Polling over Pushed Events

**Date:** June 2026
**Status:** Decided

## Context

The system spans two networks: cloud (Supabase, Vercel — always reachable) and
campus (the worker laptop, 4× OctoPrint, the printers — on unreliable Wi-Fi).
The unreliability is not incidental; it is the documented reason this project
exists (the previous system died from mDNS/multicast rate-limiting under campus
Wi-Fi load).

Several components can, in principle, command a printer: the worker (via
OctoPrint), FDM Monster (a TA dashboard that proxies stop/start to OctoPrint),
the per-printer OctoPrint UIs, and PrusaLink (the printer's built-in firmware
interface). And several mechanisms could carry "the print finished" from the
hardware up to the cloud: a webhook/event pushed by OctoPrint, or the worker
polling OctoPrint.

Two questions had to be settled to avoid a state-desync ("split-brain") between
what the printers are physically doing and what Supabase believes.

## Decision

### One source of truth, one writer to hardware

- **Supabase is the single source of truth.** Every intent — a student
  submitting, a TA cancelling or approving a flagged job — is a write to
  *Supabase*, never to a printer.
- **The worker script is the only component that commands printers** (via the
  OctoPrint API). It reads intent from Supabase and propagates it *down* to the
  hardware; it reads hardware state from OctoPrint and propagates it *up* to
  Supabase. Intent always flows top-down (Supabase → worker → OctoPrint →
  printer); state always flows bottom-up by the same chain in reverse.
- **All other printer-facing tools are read-only.** FDM Monster is monitoring
  glass — TAs may watch it but must not use its stop/start buttons for queue
  jobs, because FDM Monster cannot write to Supabase (see ADR 0003) and so any
  action taken there desyncs the database from reality. PrusaLink and the
  OctoPrint UIs are likewise readers, not control surfaces, for PrintingHub
  purposes.

Mental test for any proposed flow: replace the tool's name with "a TA's
eyeballs." Eyeballs only *watch*; they never *tell* a printer what to do. If a
sentence has a side tool *causing* a state change, the sentence is wrong.

### Polling, not pushed events, for hardware state

The worker learns printer state (printing / done / stopped / offline) by
**polling each OctoPrint on its loop** — the same loop that polls Supabase for
queued jobs. OctoPrint webhooks / event pushes are **not** used anywhere in the
hardware → cloud path.

## Alternatives Considered

**OctoPrint pushes a webhook on `PrintDone` (the "scream")** — rejected. A
pushed event is fire-and-forget: OctoPrint emits it once, does not retry, and
does not confirm receipt. Over the campus Wi-Fi — already documented as
unreliable — a single dropped event silently strands the job in `printing`
forever, with no error logged anywhere, and the student is never notified. The
failure is invisible, which is the worst kind. Polling is self-healing: a
cycle missed due to a Wi-Fi blip is recovered by the next cycle ~10s later, so
a finished print is noticed slightly late rather than never. One reliability
model (outbound polling with implicit retry) for the whole system beats mixing
"poll for the queue, push for completion."

**FDM Monster / OctoPrint UI / PrusaLink as a write path for TA cancel** —
rejected. Any of these stops the physical printer without informing Supabase,
producing split-brain. The TA cancel path goes through Supabase instead (ADR
0006).

**PrusaLink replacing OctoPrint as the control layer** — viable but not chosen.
PrusaLink and OctoPrint occupy the same layer (printer control); either could
be the worker's hands, but running *both* under one printer reintroduces the
multi-controller split-brain. The farm standardises on OctoPrint, which the
worker already integrates with.

## Consequences

- The worker's poll loop must also poll each OctoPrint's job/printer state every
  cycle, not just Supabase.
- No webhook receiver/endpoint is built for OctoPrint events.
- FDM Monster stays in the stack as read-only monitoring; onboarding docs must
  tell TAs explicitly: watch it, don't press its buttons for queue jobs (see
  ADR 0003 caveat).
- A printer reporting an unexpected state (idle when Supabase says `printing`)
  is reconciled by the worker on poll, not treated as an error from a missed
  event.
