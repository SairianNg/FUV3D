# ADR 0003: Flagged Job Resolution Mechanism

**Date:** June 2026  
**Status:** Decided (v1), Planned (v2)

## Context

When a Plate Job is set to `flagged`, a TA must be able to either approve it (→ `queued`) or reject it (→ `failed`). FDM Monster — the TA dashboard — is a third-party tool that has no knowledge of the PrintingHub Supabase schema and cannot write to it. There is no built-in approve/reject UI in v1.

## Decision

### v1 — Direct Supabase Dashboard Edit
TAs resolve flagged jobs by manually editing the Plate Job record directly in the Supabase dashboard UI. TA receives a Discord notification with the flag reason, opens Supabase dashboard, and updates `plate_job.status` to either `queued` (approve) or `failed` (reject).

This is the intended v1 flow, not a workaround. Flagged jobs are expected to be rare enough that a manual dashboard edit is an acceptable resolution path.

### v2 — Discord Bot
A Discord bot listens for a TA reaction or slash command in response to the flag notification and writes the status update back to Supabase directly. This removes the need to open a separate tool and keeps the entire TA resolution flow inside Discord where the notification already lives.

## Alternatives Considered

**TA-facing approve/reject UI** — a dedicated page on the student app or a separate admin panel. Higher build cost, deferred. The PRD explicitly lists this as Out of Scope #8 for v1.

**FDM Monster integration** — not feasible without forking and modifying FDM Monster, which the PRD explicitly rules out to avoid long-term maintenance burden.

## Consequences

- TAs need Supabase dashboard access and must know how to edit a row
- Supabase dashboard access must be granted to all TAs (not just the developer)
- The worker script must correctly handle a `status` transition from `flagged` → `queued` written externally (not by the worker itself) — it must pick up the job on the next poll cycle without special handling
- Onboarding documentation must include the "how to resolve a flagged job" Supabase steps
