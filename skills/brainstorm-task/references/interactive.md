# Interactive mode

Read when the run is interactive (`interactive`, "с вопросами").

### Question template

Ask only what the developer can answer from the current message, and never what the
repository can answer. Write every message that asks for a decision from this template,
in this order, so the question is the first thing the developer reads:

```markdown
**Question: <short title>**
<the decision, in one or two sentences in the developer's words>

**I suggest:** <the default, phrased so a plain "yes" accepts it; or "no default", and why>

**Example:** <how it is today and how it would be, with real values>

**Why:** <the facts that decide it, in words; three is usually enough>

**Otherwise:** <what another answer would mean, or the real alternatives>
```

Explain a new mechanism, label or tradeoff in the Example and Why lines; never ask
approval of an unexplained term. When several decisions are open at once, use the
template once per question, numbered; a reply such as "all good except 2" accepts the
rest. Do not ask again what the developer decided earlier, and when they correct a
premise, drop the conclusions that depend on it.

### 1. Confirm understanding

The first response is only a short readback in the user's terms asking to
confirm or correct it: no repository inspection, substantive question, design
fork, or solution. Wait; a correction replaces the understanding.

### 2. Classify, research, and compare

Name the kind of task and one concrete reason, then research; this is not an approval
gate, and the user may correct it at the next checkpoint. A question with no Scope asks one
intent question only if necessary, returns findings and a recommendation, and
stops unless the user turns it into a build request. For work that needs a
Scope, show the comparison and wait for the user's reaction
before the interview, without solution options.

The exception is a `small` or `standard` run where the repository has a clear pattern and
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

- `small` and `standard`: one compact checkpoint with Goal, Requirements, Validation, and any
  necessary Output contract or open technical direction. No second checkpoint.
- `hard`: that checkpoint, then a technical direction checkpoint only
  when an unresolved implementation choice or hard technical constraint could
  materially change the result, with only the evidence it needs.

Lay a checkpoint message out in this order: the open questions, each from the
template, or one line saying that nothing is open; the scope; then the minimal
design and its rough size in two or three lines. Nothing comes before the first
question.

Never drop an exact decision for length; an Output contract may grow to the
detail implementation needs. A requirements change invalidates
dependent technical decisions. After approval, re-audit decisions changed
during it, build the canonical scope from the audited ledger, and return it with
the report. No handoff prompt, no implementation.
