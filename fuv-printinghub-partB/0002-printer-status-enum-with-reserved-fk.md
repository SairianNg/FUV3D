# ADR 0002: Printer Status as Clean Enum with Separate Reserved FK

**Date:** June 2026  
**Status:** Decided

## Context

The PRD described printer reservation state as a single string field: `reserved_for_submission_{id}`. This embeds a foreign key inside a status string, requiring string parsing to extract the submission ID and making the field unqueryable by status alone.

## Decision

`Printer.status` is a clean enum with four values: `available`, `printing`, `reserved`, `offline`.

A separate nullable column `Printer.reserved_for_submission_id` holds the foreign key to the Submission that owns the reservation. This column is `null` when status is not `reserved`, and populated with the Submission ID when status is `reserved`.

```
Printer
  id
  status: available | printing | reserved | offline
  current_filament: PLA | PETG
  reserved_for_submission_id: uuid | null  ← FK to Submission, null when not reserved
```

## Alternatives Considered

**Embedded string (`reserved_for_submission_{id}`)** — rejected. Requires string parsing in the worker script to extract the submission ID. Cannot be filtered by status in a database query without a LIKE clause. Not indexable. Two pieces of information (status + FK) stored as one unstructured field.

## Consequences

- Worker script checks `printer.status == "reserved"` without any string manipulation
- Worker script reads `printer.reserved_for_submission_id` as a proper FK when it needs to know which submission owns the printer
- Supabase query for available printers is a clean `WHERE status = 'available'`
- `reserved_for_submission_id` must be set to `null` atomically with status transitioning away from `reserved` to prevent stale FK values
