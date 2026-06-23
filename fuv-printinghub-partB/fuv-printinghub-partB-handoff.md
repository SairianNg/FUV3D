# Handoff: FUV 3D PrintingHub — Part B Worker/Slicing Grilling Session

**Date:** June 2026
**Next session focus:** the carried-over open questions below (slicing lifecycle, filament routing, `offline` printer status), then `/to-issues` to break Part B into vertical slices, then implementation.

---

## What happened this session

Ran a `/grill-with-docs` session on the **live worker** side of the system —
the action that Part A (data model) only describes statically. Started from a
broad "I have a big stack and I'm unsure of direction" prompt and worked down
the worker design tree. Several real bugs and one reversed Part-A decision came
out of it. All resolved and written into docs.

## Decisions made this session (summary — full rationale in the ADRs)

| Area | Decision | ADR |
|---|---|---|
| Bed-clear window | Reframed from "10-min collection window" to **8-min first-dibs grace** from `PrintDone`; bed-temp gate rejected; low-stakes because printers are fungible; delete-if-unused escape hatch noted | 0004 (rewritten) |
| New status | **`cancelled`** as a distinct terminal Plate Job status (≠ `failed`); 7am sweep + TA cancel both reach it | 0006 |
| Completion rule | Redefined: a Submission is *finished* when all plates are terminal (`done`/`cancelled`/`failed`), not all `done` | CONTEXT + PRD v1.1 |
| Single writer | Worker is the **only** writer to hardware (via OctoPrint); intent only enters via Supabase; FDM Monster / PrusaLink / OctoPrint UIs are read-only | 0005 |
| Polling | Hardware state is **polled, never pushed** (webhooks would silently strand jobs on the unreliable network) | 0005 |
| 7am sweep | Now reconciles abandoned multi-plate sequences (cancels un-started siblings) and nulls the reserved FK atomically | 0001 (updated) |
| Crash recovery | **Reconciliation** runs before assignment every cycle; distinguishes "never started" (→ `failed`+alert) from "finished while dead" (→ `awaiting_bed_clear`) via OctoPrint last-job filename match + `printing_started_at` freshness guard; strand-and-surface bias | 0007 |
| Startup order | **reconcile → 7am sweep → assign** (sweep is destructive and needs trustworthy status first) | 0001 + 0007 |
| Slicing | Non-blocking subprocess; Supabase-only interface; relocatable to the school PC in v2/v3 via atomic claim | 0008 |
| Health | Heartbeat (safety-critical) + slice-duration alert + optional resource monitor, all to Discord | 0008 |
| Submission pre-plate status | Submission carries a *stored* `received/slicing/sliced/slice_failed` status for the window before Plate Jobs exist; completion stays derived | 0008 + CONTEXT |

## Reversal worth flagging to the next agent

Part A enshrined "**Submission status is never stored — always derived**." This
session refined it: *completion* stays derived, but the **pre-plate lifecycle**
(before any Plate Job exists) **is stored** on the Submission, because there are
no children to derive from yet. Not a contradiction — a scope clarification. If
the next agent sees the old absolute phrasing anywhere, this is the reconciliation.

## Artifacts (do not duplicate — read these)

All in `/mnt/user-data/outputs/`:
- `CONTEXT.md` — domain glossary (now includes: `cancelled`, Submission pre-plate statuses, Reconciliation, Stranded Job / Recovered Completion, Cancel Convergence, Single Writer to Hardware, Polled-not-Pushed, Non-Blocking Slicing, Worker Heartbeat, G-code filename convention)
- `PRD-v1.1-data-model.md` — Part A, updated (new statuses, fields, decisions)
- `PRD-PartB-worker-and-slicing.md` — **this session's PRD** (worker loop, reconciliation, cancel, slicing, health) + seam sketch
- `0001-operating-hours-and-overnight-bed-clear.md` — updated (sequence reconcile + ordering)
- `0002-printer-status-enum-with-reserved-fk.md` — unchanged
- `0003-flagged-job-resolution.md` — unchanged
- `0004-bed-clear-exclusive-window.md` — rewritten
- `0005-single-writer-to-hardware-and-polling.md` — new
- `0006-cancelled-status-and-ta-cancel-flow.md` — new
- `0007-worker-reconciliation-on-restart.md` — new
- `0008-slicing-architecture-and-health.md` — new

## Open questions for next session (carried, not yet grilled)

1. **`slicing` claim/lifecycle** once a second slicer is real: collision handling, stale-claim recovery (a slicer that claimed then crashed).
2. **Slice failure surfacing** beyond `slice_failed` — student notification timing, and whether a partially-arranged submission can leave orphan state.
3. **Filament routing in v1**: PRD defaults everything to PLA, but `filament_type` + routing logic already exist in the model. Is the routing dead code or quietly active? Untested-active code is a trap — decide and either disable or test it.
4. **`offline` printer status**: nothing currently *sets* it. What detects an unreachable OctoPrint? How does it interact with reconciliation — a job `printing` on a printer that just went `offline`, strand or wait? Does it alert the TA?
5. **TA control blast radius** (raised, not grilled): v1 gives every TA raw Supabase write access (per ADR 0003). One fat-fingered row runs all 4 printers wrong. Is a tiny safe approve/reject/cancel wrapper (the v2 Discord bot, pulled forward) worth it? The Discord bot in ADR 0003 is already half of this.

Note: questions 1–2 are the same root gap that produced the Submission pre-plate
status — *slicing happens before Plate Jobs exist*. The status modeling is done;
the operational details (claims, failure UX) are not.

## Suggested skills for next session

- `/grill-with-docs` — to grill the open questions above (especially `offline` detection and filament routing — both are "untested assumption" traps).
- `/to-issues` — when ready to break Part B (and the confirmed seams in `PRD-PartB-worker-and-slicing.md`) into independently-grabbable vertical slices for the dev. Confirm the seam sketch first.
- `/to-prd` — only if a new area opens up that needs its own PRD; Part B's PRD already exists.

## Project context (unchanged from prior handoff)

- **Stack:** Supabase (state + file storage, single source of truth), Vercel (student frontend), worker script on a dedicated makerspace laptop, OctoPrint per printer, FDM Monster as **read-only** TA monitoring, Resend for email, Discord webhook for TA alerts. A spare **school PC** exists for offloading slicing in v2/v3.
- **Team:** Sai (TA/owner) + one frontend dev. Self-described vibe coders. Managed infra preferred over self-hosted.
- **Budget:** $0 recurring, all free tiers.
- **Printers:** 4× Prusa MK3S+. **Hours:** 7am–11pm.
