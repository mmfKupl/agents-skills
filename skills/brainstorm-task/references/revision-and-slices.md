# Revising a scope and delivery slices

Read when revising an existing scope, or when splitting one task into delivery slices.

## Revising an existing scope

The baseline is the latest complete version of the spec, scope, or prior
result that the user supplied, referenced, or approved, recovered exactly from
the source or conversation history, not a summary; if none is accessible, ask
for it before claiming an exact comparison. Focus on the changes and what they
invalidate. Keep unchanged confirmed decisions unless a new detail contradicts
one, changes its consequences, or makes its evidence stale.

Keep a baseline-to-current change ledger of meaningful requirement and
contract changes: Added, Changed (old and new value), Removed, ignoring
wording, order, formatting, and section moves. An omitted baseline item is
removed only when the user removes it or an approved decision makes it
impossible.

## Define delivery slices

A request with several independently valuable tasks is scoped whole, also in
autopilot: each task goes into a slice, tasks that change the same code share one, a
slice that depends on another is joined with it, so every slice left can be built at
the same time as the others (the developer can still ask in words for steps in order),
and when only one is left there are no slices. Define slices, each its own pull
request, only when every part can be merged by itself without complications: it
works alone, with no temporary flag, no stub and no branch on top of another pull
request. A task that does not split this way stays one pull request, whatever its
size: every run pays for its own reviews and pull request checks, so only parts built
side by side repay a split, and pull requests one after another are slower than one
large one. Each slice states:

- `Outcome`: the independently understandable result it establishes;
- `Consumes`: exact behavior or contracts required from earlier slices;
- `Produces`: exact behavior or contracts later slices may rely on;
- `Depends on`: earlier slices, or `none`;
- `Owns`: the modules or paths it changes;
- `Validation`: observable evidence that the slice delivered its contract.

Name the slices with `Depends on: none` that own different paths, or change
different places of a file they share, as ones that can be built at the same time.

Describe contracts with exact approved names, values, formats, and
relationships, not 2-5 minute coding steps, files, helpers, or code shape
unless the user approved them as a real constraint.

## Revision summary

Show `Changes from previous version` from the audited change ledger, not a
prose diff: meaningful Added, Changed (`old -> new`), and Removed items with
exact names, values, limits, and contract details, omitting empty categories,
or say nothing material changed. The scope stays authoritative; the summary
holds no requirement missing from it.
