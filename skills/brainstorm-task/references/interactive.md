# Interactive mode

Read when the run is interactive (`interactive`, "с вопросами"). Stage numbers refer to the Brainstorm mode stages of `SKILL.md`; the question template is there too.

### 1. Confirm understanding

The first response is only a short readback in the user's terms asking to
confirm or correct it: no repository inspection, substantive question, design
fork, or solution. Wait; a correction replaces the understanding.

### 2. Classify, research, and compare

Name the path and one concrete reason, then research; this is not an approval
gate, and the user may correct it at the next checkpoint. A Spike asks one
intent question only if necessary, returns findings and a recommendation, and
stops unless the user turns it into a build request. For Bounded or
Architectural work, show the comparison and wait for the user's reaction
before the interview, without solution options.

The exception is Bounded work where the repository has a clear pattern and
general practice agrees with it: do not spend a turn on the comparison. Send one
message with the finding in two or three sentences, including what the request
missed, such as more affected cases; then the first interview question from the
template; then where the problem is in the code.

### 3. Interview one decision at a time

Interview even when the description seems detailed: one focused question per
message (this limits decisions, not explanation), no repeated settled facts.
Establish every relevant high-impact decision among:

- desired outcome and affected users;
- observable behavior and important current behavior to preserve;
- required scope, optional scope, and explicit exclusions;
- compatibility, data, permissions, rollout, failure, and operational
  constraints, only where the task touches them;
- observable evidence that would prove the task complete.

Ask another question only when its answer can change the goal, boundary,
approach, risk, or acceptance criteria, but always at least one to confirm the
highest-impact assumption. If an answer changes the boundary or the
comparison's basis, redo the affected research and show the corrected
comparison before options.

### Checkpoints

- Bounded: one compact checkpoint with Goal, Requirements, Validation, and any
  necessary Output contract or open technical direction. No second checkpoint.
- Architectural: that checkpoint, then a technical direction checkpoint only
  when an unresolved implementation choice or hard technical constraint could
  materially change the result, with only the evidence it needs.

Lay a checkpoint message out in this order: the open questions, each from the
template, or one line saying that nothing is open; the scope; then the minimal
design and its rough size in two or three lines. Nothing comes before the first
question.

Never drop an exact decision for length; an Output contract may grow to the
detail implementation needs. A requirements change invalidates
dependent technical decisions. After approval, re-audit decisions changed
during it, build the canonical scope from the audited ledger, and return it as
Report says. No handoff prompt, no implementation.
