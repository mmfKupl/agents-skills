# Routing and implementation slicing

Read this before preflight for a preliminary Deep, Critical, or Exceptional task,
when the source scope has Delivery slices, and before any model promotion or
diagnosis job. Preflight names the exact route; this explains how it is chosen.

## Critical and Exceptional

Critical indicators include security, authentication, permissions, billing,
persistence, migrations, destructive behavior, concurrency, public contracts,
and low-validatability changes.

Exceptional requires concrete evidence for at least one of these conditions:

- the task combines several critical contracts, lacks a reliable local pattern
  for the core decision, and is difficult to validate or roll back;
- the key decision requires novel architecture across several tightly coupled
  subsystems;
- `claude-opus-5-5` high or xhigh already made a conceptual error or could not
  produce an approvable contract from sufficient context. On Claude, an Opus xhigh
  route already runs on Fable high, so the next step there is Fable xhigh.

Do not select Exceptional for a single familiar authentication, permission,
billing, migration, concurrency, or public-contract change with an established
pattern. Record the evidence that justified every Exceptional route.

## Slices and routes

Use one implementation job by default for Fast and Standard work. Do not split
a small coherent change merely to create more agents.

Before preflight, identify whether a preliminary Deep, Critical, or Exceptional
task contains multiple independently bounded layers or responsibilities. When
one worker packet would combine several such areas, propose ordered
implementation slices. Typical boundaries are a migration or persistence
contract, backend enforcement, API or token contracts, frontend behavior, and
integration coverage. Slice by responsibility and dependency, not by arbitrary
file count.

When an approved source scope already contains Delivery slices, use them as the
starting decomposition. Preserve their exact `Consumes`, `Produces`, `Depends
on`, and `Validation` contracts while resolving concrete owners and paths from
the current repository. Preflight may revise the decomposition only when it
cites repository evidence that the approved handoff is impossible or unsafe;
do not silently merge, reorder, or reinterpret an approved slice contract.

Require preflight to approve either one implementation job or an exact ordered
slice plan. Every slice must state its responsibility and owned paths,
dependencies, consumed and produced behavior or interfaces, acceptance
evidence, focused validation, and replan triggers. All approved slices remain
under the same contract revision and use separate fresh runner jobs. Keep one
worktree writer active at a time, inspect each result and diff before starting
the next slice, and run
postflight on the combined implementation after all slices finish. A slice
that invalidates the approved boundary, ordering, behavior, or critical
contract stops the sequence and returns to fresh preflight.

Use `claude-sonnet-5-5` medium for confirmed Fast implementation and high for
confirmed Standard implementation. Fast postflight uses `claude-opus-5-5` low;
Standard postflight uses `claude-opus-5-5` medium. A conceptual failure despite
sufficient context, newly ambiguous requirements, or novel coupled behavior
requires fresh preflight to reassess the affected scope and its profile. When
that preflight keeps the Standard profile, the next writer may use Sonnet xhigh;
move implementation to Opus only after Sonnet xhigh also fails conceptually or
the profile changes. Ordinary lint, type, formatting, build, or test
failures alone do not justify changing models. Keep the Standard postflight
floor at `claude-opus-5-5` medium while the task remains Standard.

For Deep implementation, use `claude-opus-5-5` high. A conceptual failure, novel
architecture without a strong local precedent, or several inseparable coupled
layers may require a fresh preflight and Exceptional routing for the affected
slice. A lint, type, formatting, build, or ordinary test failure alone is not a
promotion reason.

For a visual or prose slice in a Deep, Critical, or Exceptional plan, use
`claude-sonnet-5-5` high. Use Sonnet xhigh only for a Critical visual slice that
combines several concrete factors from the next paragraph. A visual slice that
changes a critical contract or carries the exceptional decision is not a
visual slice for routing; route it like any other slice.

For Critical implementation, keep a bounded slice with an established
repository pattern on `claude-opus-5-5` high. Use Opus xhigh only when the exact slice
combines several concrete factors: security/auth reasoning, concurrency, complex
migration, costly public-contract change, difficult validation or rollback,
or a prior conceptual failure by Opus high. Reserve Opus max for quality-first
work after a lower Opus tier fails conceptually; do not apply it automatically.

For Exceptional implementation, start ordinary bounded slices on `claude-opus-5-5`
high. Use `claude-fable-5-2` high only for the exact slice carrying the Exceptional
evidence. Do not promote mechanical writing, deterministic migrations,
generated bindings, or straightforward UI work merely because another slice is
Exceptional. Use Fable xhigh only after Fable high makes a conceptual error or
when preflight cites several inseparable Exceptional factors; never select
Fable max automatically.

Every preflight result names one profile, its slice types, and any route override, never
a range; `dispatch` turns them into exact models. Use `claude-haiku-5-5` medium for bounded
exploration and factual lookup: locating files, tracing an established flow,
or extracting facts from documentation. Use Haiku high when several sources
must be correlated within a clear factual question. This applies to bounded
factual subtasks even within a higher-profile task; main or the requesting gate
owns the interpretation. Architecture, security judgments, difficult root-cause
analysis, and other decision-determining questions use the requesting gate's
exact tier or the higher tier justified by that question's own risk.

Independent review means a separate reviewer with fresh context at the table's
postflight tier, on the vendor the Vendor section picks. It does not
automatically require Fable. Use Fable for an
unresolved review question only when its concrete reasoning difficulty meets
the Exceptional criteria; follow the normal preflight and ceiling rules.

Route diagnosis at `claude-opus-5-5` high for Fast or Standard work,
`claude-opus-5-5` high for Deep work, and `claude-opus-5-5` xhigh when the unresolved
cause itself carries the Critical profile. Use `claude-fable-5-2` high only when the
unresolved cause itself meets the Exceptional criteria. Diagnosis runs on the
vendor the Vendor section picks.
Always apply the selected ceiling to diagnosis and specialists.

## Fable on Claude

On Claude, every route at `claude-opus-5-5` xhigh runs as `claude-fable-5-2` high instead of
`claude-opus-5-5` xhigh. That covers Critical preflight, postflight, and diagnosis, the
specialists of a Critical gate, and the `critical-combined` slice. Fable 5.2 scores higher
at about the same cost per task. `dispatch` and `route` apply this; Jobs on Codex keep the GPT peer of Opus at xhigh.
Under a ceiling below Fable (`E Opus`, or `M` on Opus) the job stays on Opus xhigh.

Fable's safeguards refuse much security work. A refusal is not a result: use a simpler
model. When a safety refusal stops a routed Fable job, Exceptional Fable jobs included,
`dispatch` reruns it at once on Opus xhigh. The rerun's packet warns the job about any
partial edits, and the summary names the refused job under `refused`. The runner cannot
see a soft refusal: a Fable report that declines or cuts short part of an auth,
permission, or security question. Discard such a report and dispatch the same job with
`--model claude-opus-5-5 --effort xhigh --reason "Fable refused"`. In subagent mode, do the
same with an `opus` Agent job (in Antigravity, `references/antigravity.md`) at xhigh.

Fable also has a usage limit of its own, while Opus still runs: "You've hit your Fable
limit · resets …". A routed Fable job that it stops reruns the same way, with the stopped
job under `fable_limit`. A chat from `agent-run-manifest chat`, such as the Final Review,
sends the same message again on Opus one effort higher, Fable high as Opus xhigh: a
stopped first turn starts over as a new session in the same worktree, and a later
turn goes on in its session. In subagent mode, rerun the job as an `opus` Agent job (in Antigravity, `references/antigravity.md`).
