# Develop Task Orchestration Decision Record

## Status

Accepted on 2026-07-31. This is the durable architecture reference for
`develop-task`. The executable algorithm lives in
`skills/develop-task/SKILL.md`; concrete role contracts live in `agents/`.
Keep the invariants and routing policy below aligned with those files, without
duplicating their full operational instructions here.

## Goal

Make the main agent an orchestration and integration layer while assigning
non-trivial implementation to a model selected for the task. Preserve strong
independent review, avoid conflicting writers, and make escalation cheaper than
repeating weak attempts.

Use supervised one-shot runner jobs and YAML artifacts by default so every
delegated role starts fresh and has bounded context. Preserve the previous
direct-subagent behavior as an explicit per-run user fallback.

The workflow handles one coherent repository implementation task. It does not
invent product requirements.

## Decisions

1. `preflight-review` and `postflight-review` are mandatory for every
   implementation task, including Fast work. There is no approved
   `develop-task` path that waives either gate.
2. One preflight approval covers one exact implementation-contract revision.
   Repeat preflight before every postflight-directed fix classified as
   `substantive` or `replan`. Only a deterministic local `mechanical`
   correction may reuse the current revision without another preflight.
3. The main agent owns intent, routing, evidence, gate challenges, integration,
   and lifecycle. In runner mode it delegates every implementation; in the
   direct-subagent fallback it may write code only for a confirmed Fast profile.
4. Use one generic `implementation-worker` role for every runner-mode task and
   for all non-Fast direct-subagent work. Fast and Standard work normally
   uses one job. A multi-area Deep, Critical, or Exceptional contract may use
   several ordered fresh jobs of that same role, each owning one bounded slice.
   Each slice names the interfaces it consumes and produces. Do not add
   language-specific workers.
5. At most one agent may mutate a shared worktree at a time. Code writing and
   potentially write-producing validation are serialized through the same
   authorized-mutator state.
6. Review gates and generalist specialists are read-only. Gates request
   specialists; the main agent dispatches them through the selected backend and
   returns raw evidence to the requesting gate for interpretation.
7. Shared custom-agent TOML files do not pin a model or reasoning effort. Every
   consuming workflow selects an explicit callable model ID and effort for each
   delegated job. Runner jobs start fresh; direct-subagent jobs use a no-history
   or bounded-history fork.
8. Writer handoff uses a strict contract boundary and a flexible implementation
   hypothesis. Evidence that invalidates the approved boundary produces
   `replan_required`; local implementation choices do not.
9. Postflight classifies the next implementation mutation as `none`,
   `mechanical`, `substantive`, or `replan`. A first mechanical finding may
   return to the same writer under the current revision. Substantive and replan
   fixes require a fresh preflight and new contract revision before editing. A
   repeated conceptual error, unexpected risk growth, or persistent low
   confidence also causes replan and/or promotion to a stronger model.
10. Any implementation-affecting mutation after approval invalidates that
    approval and requires new diff inspection, affected validation, and
    postflight.
11. Repository-specific owner maps and commands are conditional references, not
    generic orchestration rules.
12. Select one delegation backend per run. `runner` is the default for every
    gate, specialist, and implementation worker. `subagents` is selected only
    by an explicit user instruction not to use the runner or to use subagents.
13. Runner mode uses one private App Server process per immutable YAML job. The
    main thread owns the semantic run plan and prepares task documents; the
    one-shot manifest helper validates each task, creates its immutable job
    directory, atomically registers it, reconciles result-derived execution
    fields, and owns terminal run timestamps in `run.yaml`. Runner processes
    own unique result files. No daemon, MCP server, batch engine, or
    model-driven polling is part of the workflow.
14. Every runner-mode role, including Fast implementation, uses a fresh worker.
    Direct-subagent mode preserves the prior option for main to implement a
    confirmed Fast task.
15. A runner follow-up is a new job with the same role, tier, ownership, and
    explicit prior artifacts. Same-writer and same-gate semantics do not imply
    hidden thread continuity in runner mode.
16. After one attempted fix leaves the same observable failure unresolved,
    stop speculative edits and require a fresh read-only root-cause diagnosis
    before another preflight and implementation mutation.
17. A final response is a terminal-state decision, never a progress update. It
    requires no active work or available next action; runner mode additionally
    requires a reconciled and atomically finalized `run.yaml`.
18. Runner context rotation uses absolute latest-turn token counts rather than
    a percentage of the reported model window. Profile budgets set both soft
    checkpoint and hard interruption thresholds.
19. Live foreground work and post-PR lifecycle checks use five-minute silent
    long polls. Unchanged state produces no commentary or extra status probes.
    Once a GitHub Actions run ID is known, an available
    `gh run watch <id> --exit-status` is the mandatory foreground watcher.
20. The approved task scope is closed. New behavior, defenses, abstractions,
    edge cases, tests, and validation require an explicit requirement, a
    reproduced failure or reachable state demonstrated by current code, data,
    or logs, an existing supported contract, or a concrete reachable
    security/correctness failure at the changed boundary. Hypothetical future
    use and generic best practice do not justify code.
21. Model routing has three run-wide modes. `adaptive` preserves the matrix;
    `explicit_ceiling` (`E`) caps every delegated job at a user-selected
    supported model; `main_ceiling` (`M`) caps every delegated job at the model
    selected for the main chat. A ceiling is strict and never triggers a request
    to lift it. Runner mode records and enforces it in `run.yaml`; direct-subagent mode
    checks it before every spawn.

## Execution Profiles

Every delegated job receives one exact model and effort, never a range.
`Critical` describes impact and reversibility. `Exceptional` describes the rare
reasoning need that justifies Astra, so one does not imply the other.

| Profile | Typical shape | Preflight | Implementation | Postflight |
| --- | --- | --- | --- | --- |
| Fast | Established local pattern, low blast radius, narrow validation | `gpt-5.6-terra` medium | Runner worker on `gpt-5.6-luna` medium; direct fallback uses main or a Luna worker | `gpt-5.6-terra` medium |
| Standard | Clear requirements, non-trivial but bounded logic | `gpt-5.6-terra` high | Worker on `gpt-5.6-terra` medium by default | `gpt-5.6-terra` high |
| Deep | Cross-layer, novel, ambiguous, high-risk, or hard to validate | `gpt-5.6-sol` high by default | Worker on `gpt-5.6-terra` high by default | `gpt-5.6-sol` high by default |
| Critical | Multiple critical risks, costly failure, low reversibility, or failed lower-tier reasoning | `gpt-5.6-sol` xhigh by default | Bounded known-pattern slice on `gpt-5.6-terra` high; evidence-based promotion to Sol | `gpt-5.6-sol` xhigh by default |
| Exceptional | Evidenced reasoning difficulty beyond Critical, such as novel coupled architecture or a prior Sol conceptual failure | `gpt-6-astra` high by default | Ordinary slices use `gpt-5.6-sol` high; only the exact exceptional slice uses Astra | `gpt-6-astra` high by default |

Routing adjustments:

- Apply the routing matrix first to obtain the requested model. When `E` or `M`
  is active, select the lower model in the fixed Luna < Terra < Sol < Astra
  order and preserve the matrix's reasoning effort. Record both models when
  they differ. Preflight and later promotions do not cross or request removal
  of the ceiling.

- Raise Standard implementation to `gpt-5.6-terra` high only when preflight
  names concrete reasoning uncertainty, unfamiliar patterns, or difficult
  validation.
- Promote a Deep or Critical implementation slice from `gpt-5.6-terra` high to
  `gpt-5.6-sol` high only for evidence of novel architecture without precedent,
  security/auth reasoning, concurrency, a complex migration, a costly public
  contract, inseparable coupled layers, difficult validation or rollback, or a
  prior Terra conceptual failure. Ordinary tool or test failures do not count.
- Use Sol xhigh for implementation only when several promotion factors combine
  or Sol high has already failed conceptually. Reserve max for exceptional
  quality-first work after a lower Sol tier conceptual failure.
- Use Astra only for evidenced Exceptional reasoning. Ordinary implementation
  slices in an Exceptional task stay on Sol high. Astra xhigh requires several
  inseparable Exceptional factors or a conceptual failure by Astra high; never
  select Astra max automatically.
- Do not silently downgrade when a selected model or role is unavailable. Use
  an equivalent-or-stronger approved route or stop explicitly.

Known deterministic validation commands run directly after writer ownership is
released. A log-classification-only agent may use Luna low or medium; semantic
gates retain their configured tier. Diagnosis uses Terra high for Fast or
Standard, Sol high for Deep, Sol xhigh for a Critical unresolved cause, and
Astra high for an Exceptional cause.
Evaluate routing with existing run artifacts: role/model/effort counts,
uncached input and output, cached input, promotions, first-pass postflight
approval, and repeated fix cycles.

Critical indicators include security, authentication, permissions, billing,
persistence, migrations, destructive behavior, concurrency, public contracts,
and low-validatability changes.

## Ownership Model

```text
main orchestrator
  -> optional parallel read-only discovery jobs
  -> mandatory read-only preflight job
  -> one implementation writer job for Fast/Standard
     or ordered bounded writer jobs for an approved multi-area Deep/Critical/Exceptional plan
  -> focused validation under controlled mutation ownership
  -> mandatory independent read-only postflight job
  -> classify next mutation
     -> mechanical: same revision and writer responsibility
     -> substantive/replan: new revision and fresh preflight before writer
  -> main accepts and performs allowed lifecycle actions
```

Runner mode records that sequence outside the worktree under a private
temporary `run.yaml` plus immutable task/result job directories. A companion
one-shot helper reconciles the manifest after every job and finalizes it before
the main thread ends. Direct-subagent mode uses the collaboration lifecycle
without runner artifacts.

Parallel implementation is unsupported by this design, including across
separate worktrees. It remains deferred until ownership, isolation, integration,
conflict handling, combined validation, and combined postflight mechanics are
specified explicitly.

## Handoff Contract

The writer receives:

```text
Goal:
Acceptance criteria:
Owned paths/responsibility:
Slice dependencies:
Interfaces consumed:
Interfaces to produce:
Out of scope:
Relevant repository evidence:
Contracts to preserve:
Implementation hypothesis:
Dirty-tree constraints:
Validation commands/expectations:
Replan triggers:
Expected return:
```

Strict fields are goal, acceptance criteria, ownership, out-of-scope boundary,
preserved contracts, validation expectations, and replan triggers. The
implementation hypothesis is intentionally revisable inside those boundaries.
For multi-slice work, dependencies and consumed or produced interfaces are also
strict.

The worker returns one of:

- `implemented`: completed inside the approved packet;
- `replan_required`: safe completion requires a boundary or contract change;
- `blocked`: a concrete condition such as dirty overlap, missing context,
  unavailable access, or unavailable approved validation prevents progress.

Replan applies only to a need beyond or different from the approved packet. An
already approved cross-layer change, dependency, or user-visible feature is not
itself a replan trigger.

## Gate Semantics

Implementation starts only when preflight returns both:

- `Decision: proceed`;
- `Routing status: confirmed`.

`upgrade required` implies `revise first`. An unresolved Blocking specialist
request also prevents proceed.

Postflight approval requires no Blocking findings and no unresolved Blocking
specialist request. It reviews the actual diff and validation evidence, not the
writer summary. The postflight model may not be below the effective risk shown
by the final diff.

Every postflight decision also classifies the next implementation mutation:

- `none`: no implementation mutation is required;
- `mechanical`: one deterministic local correction with no new technical
  decision, coordinated edit, contract change, material validation change, or
  profile change; the current revision remains valid;
- `substantive`: a non-trivial fix inside the overall task boundary; create and
  preflight a new contract revision;
- `replan`: the approved boundary, contracts, validation obligations, critical
  risks, or profile changed; create and preflight a new contract revision.

Anything beyond a single deterministic local correction is `substantive`, and
uncertainty resolves toward fresh preflight. The main agent may add a preflight
but may not waive one required by postflight.

`Preflight Required` is `yes` exactly for `substantive` and `replan` and `no`
for `none` and `mechanical`. `Approval: yes` is valid only with `Next Change
Class: none`. A missing or inconsistent classification is an incomplete gate
response and returns to the same postflight responsibility for correction.

Gate challenges are evidence-based and return to the same gate. The main agent
does not silently overrule a gate.

## Failure And Promotion Policy

- First local defect: preserve the writer responsibility when appropriate, but
  route by next-change class. Mechanical fixes reuse the current revision;
  substantive fixes receive a fresh preflight and revision before the writer.
- Repeated conceptual defect: stop the writer, reassess the contract and
  profile, then promote or replace the writer with explicit ownership transfer.
- Same observable failure after an attempted fix: stop edits, capture the exact
  reproduction and failed hypothesis, and run a fresh read-only root-cause
  diagnosis before another preflight or writer job.
- Scope, owner, behavior, or contract drift: `replan_required`, followed by a
  new preflight decision before edits continue.
- Missing requirements: stop for requirements discovery or user input.
- Unavailable mandatory gate: fail closed.
- Three unresolved postflight cycles or five evidence-based gate challenges:
  stop for a user decision rather than looping indefinitely.

## Validation And Approval State

Tests may update snapshots, generated files, caches, or lockfiles. Run such
checks while the current writer owns mutation or after an explicit mutator
transfer. Reinspect status and diff afterward.

Rebases, conflict resolution, formatting, generated-file changes, and tracked
test output after approval all invalidate approval. Any such mutation beyond a
single deterministic local correction also creates a new contract revision and
requires fresh preflight before editing, including a voluntarily accepted
Recommended or Optional implementation change.

## Shared Reviewer Compatibility

The specialist roles are reused by `review-task`, so removing fixed TOML
reasoning defaults requires every caller to route them explicitly.
`review-task` therefore owns its own standard/deep/audit model policy; changes
to these shared roles must check every caller rather than assuming
`develop-task` is the only consumer.

## Repository-Specific Context

UI Bakery guidance lives in
`skills/develop-task/references/ui-bakery.md` and loads only when repository
evidence identifies the monorepo. Other repositories use their own `AGENTS.md`,
nearby code, and local validation commands without paying for Bakery context.

## Scope Deliberately Deferred

- language- or framework-specific implementation workers;
- multiple simultaneous writers in one worktree;
- a numerical complexity score;
- automatic fallback to weaker models;
- replacing independent gates with main-agent self-review.

## Validation Checklist For Workflow Changes

Before publishing a revision:

1. Validate skill frontmatter and metadata.
2. Parse every custom-agent TOML file.
3. Run `git diff --check` and scan for stale fixed-routing or main-only rules.
4. Install into a disposable Codex home and verify the skill, references,
   metadata, and custom roles are copied.
5. Forward-test fresh-context Fast and worker-delegated scenarios, plus replan,
   promotion, Bakery/non-Bakery, and dirty-tree cases when routing/runtime access
   permits.
6. Confirm from traces that every implementation and postflight job names its
   `contract_revision` and exact approving preflight, all required repeat
   preflights ran, the route was exact, and only one authorized mutator existed
   at any moment.
7. Forward-test both delegation selections: default runner jobs for gates,
   specialists, and implementation; and explicit user opt-out to direct
   subagents with no runner artifacts.

## Final Review (2026-11-26)

The developer: "каждый раз когда я делаю develop-please + develop-task то я потом в
конце руками еще запускаю review-task и уже потом читаю что мне ревью выписало. там
очень удобно и понятновсё структурировано, и часто еще находятся какие-то файндинги.
я думаю что нужно доработать develop-task чтобы я перестал как обезьяна одно и то же
делать".

What they decided:

- What to fix: "нужно пытаться чинить всё, если это не какие-то продуктовые решения а
  реально баги которые появились тут. кароче оставлять только то, чтореально нужно
  решить мне", and "чинить нетолько файндинги а еще и упрощения там пишутся".
- The report: "в финальном отчете писать что было пофикшено в том числе тоже".
- The loop: "после фиксов запускать еще раз полный ревью. но после него уже не
  запускать фиксы".
- The old mode where review-task ran inside postflight when both skills were named:
  "это надо удалить получается". Removed from develop-task, composed-workflows.md,
  agent-runner.md, and review-task.

The agent's own choices, not the developer's words: the review runs after the commit
and PR step, in a fresh `agent-run-manifest chat`; it is skipped for a Fast change; its
report is given in full after develop-task's report; postflight stays as it was.

## Brainstorm report (2026-11-26)

The developer: "последние отчеты осле брейншторм таска мне очень сложно читать,
первая половина выглядит не связано со второй. мб можно как-то тоже подогнать под вид
из ревью? а отчет писать в файл и добавлять ссылкой чтобы я его посмотрел а не стена
текста в чате?"

- The chat gets a report with the headings of a review report; the scope goes to
  `.agent-reports/<date>-<ticket>-scope.md` and the report links to it.
- The agent's own choice: which headings the report has, and that requirement and
  validation lists stay out of the chat.

## File links in Remote Control chats (2026-11-27)

A file link in a chat on the server showed "Can't read this file". Found in the Remote
Control log: the chat's working copy is removed when the chat ends with no changes
("removed worktree" at the minute of its last answer), as the Claude Code docs on
worktrees say for a clean copy. Six of the last fourteen chats had lost theirs. Offered:
links to GitHub, keeping the copies, or nothing. The developer chose: "Ссылки на
GitHub". The rule is in `global/AGENTS.md`, only for chats whose working directory is
such a copy.
- 2026-11-27, from a run's own Suggestions that the developer called good: in an
  autopilot report three of four questions had to be asked again, because they used
  terms ("вектор", "ключ для передачи") with no word on what they are. The report's
  questions now follow the interview template and its rule to explain a mechanism in
  plain words with an example.

## develop-please by default in UI Bakery (2026-11-27)

The developer: "мне надоело писать девелоп плиз каждый раз. Давай внеси в правила
девелоп таска работы с бецкери репозиторем что девелоп таск всегда идёт с девелоп плиз
если не просили обратное". The rule in `skills/develop-task/references/ui-bakery.md`
already said "always together", but loaded develop-please only before the first commit,
too late for its branch and Linear steps, and named no way out. Now it loads as soon as
the repository is identified, and runs without it only on the developer's word in the
request. The shared develop-please skill is not changed.
- 2026-11-27: the first run with the Final Review (UIB-6214, PR #7699) ended with
  36,000 characters in 372 lines: develop-task's report and the second review's report,
  each with its own questions, checks, and Details. The developer: "вывод после раоты
  девелоп плиза нового с ревью очень большой и невозможно читать". Now both reports go
  to `.agent-reports/<date>-<ticket>-develop.md`, and the chat gets What changed, one
  merged list of questions, the review in brief, State, the link, and Suggestions.

### 2026-11-28: four fixes from a run's Suggestions

The developer passed on a run's Suggestions ("во смотри что еще") and agreed to all four
("Да, все"):

- `references/agent-runner.md` describes `agent-run-manifest chat` for the Final Review,
  with an example and the clean-up of its working copy and branch: the run had to read
  `--help` and remove two copies and two branches by hand.
- `preflight-review` and `postflight-review`: what breaks the literal text of a stated
  requirement is never an accepted risk. Both gates had accepted two silent drops of a
  record against "no advisory is dropped silently", and the Final Review raised both.
- `code-simplicity-review`: a test called a duplicate needs a concrete break of our code
  on which both tests fail. A test it cut was one the first review asked to restore.
- `review-task`: a repeat review after a round of fixes sends its candidates to
  verifiers like any review. A second review had skipped them.

### 2026-11-28: five more from a run's Suggestions, and pull request descriptions

From the next Suggestions the developer took four ("ок") and turned down choosing the
base of a pull request by the neighbouring ones ("не надо"):

- the stand registry counts 7 GB for `automation`, which runs with a 16 GB heap and took
  6.4 GB; `earlyoom` then killed the stand's backend. The stand skill of UI Bakery gets a
  table of what each service takes in uibakery/uibakery#7711;
- the UI Bakery notes give the recipe for one `bakery-cloud` test: `bakery` sets
  `failIfNoTests`, so `-Dtest` also names a `bakery` test;
- exit code 143 is `earlyoom`'s SIGTERM (its journal showed `java` killed at 22:47, 22:56,
  and 23:06 on 2026-11-27), not parallel database runs: read the free memory first and
  run heavy runs one after another;
- the Final Review's second review targets the new pull request when it changed.

The developer also asked why the latest pull requests had no description ("еще почему-то
последние пры все без описания"). `$develop-please` forbids one, and since develop-task
always runs with it in UI Bakery (2026-11-27) none got one. The UI Bakery notes now
replace that rule with a description in English: `Closes`, What changes, Why, How to
check ("ок") After hearing that this goes against the team's rule: "Да окей, делаем против
правила".


From the next Suggestions, about the length of a commit title: the repository's
`AGENTS.md` names 120 characters, and commitlint rejects more than 100. The developer
chose a note of our own over a pull request to the team's file ("хотя да, лучше заметку
нам"): the UI Bakery notes keep the first line within 100.

From the same Suggestions the developer took two more ("делай 1 и 3"):

- a Final Review on Fable stopped on Fable's own usage limit ("You've hit your Fable
  limit · resets Nov 29, 6am (UTC)", UIB-6769 and UIB-6765 on 2026-11-28) and left no
  report. `dispatch` reran a Fable job only after a safety refusal and `chat` never. Now
  both go on on Opus: a job on Opus xhigh, a chat on Opus one effort higher with the
  same message;
- the base branch is merged before each final review, not after it. The developer
  added: "но еще и стоит как-то проверять что поменялось после слияния, ведь можно
  лишний раз запустить ревью которое ничего нового не найдет а юзедж и время потратит".
  So a merge after a review repeats it only when a conflict was resolved or the merge
  changed a file of the pull request; otherwise only the checks run again.

### 2026-12-01: three from the UIB-6787 run's Suggestions

The developer passed on four and said to do as advised ("то как советуешь делай"):

- the Reduction Pass cut `Mockito.verify(inputMessage, Mockito.never()).getBody();`
  from the test of the new refusal, because the order "refused before the body is read"
  was proved by a test of another refusal. The Final Review brought it back: without it
  the test failed on the break only through a `NullPointerException` of the mock. The
  `code-simplicity-review` role now keeps an assertion of an order or an absence that a
  requirement names on a path the change adds, and one without which the test fails
  only by an accident of its setup;
- `agent-runner.md` gave the Final Review's `chat` command without `--run-dir` and did
  not name `result-1.md`, so the run took both from its own notes on the machine. Both
  are there now. The cleanup command next to it failed on Claude Code's locked working
  copy (`fatal: cannot remove a locked working tree`, git 2.54); it has `--force` twice;
- two `sed` masks in the run matched nothing and printed lines with values. The run
  asked for a script that compares secrets. A comparison is one `cmp` line, and the
  fault was the mask, which prints the secret when it does not match. The global rules
  get "Secrets stay out of the output": print the part you need, never a masked line;
- not done: a `--env NAME=value` flag for `bakery-dev-docker.sh e2e`. The script does
  not pass variables to the e2e container, as the run said, but the line it added to
  `assets/compose.yaml` in uibakery/uibakery#7720 is the better fix: with a flag the
  new e2e would be skipped for everyone who did not pass it.

## A skill to call the other agent (2026-11-28)

The developer asked for one skill that tells an agent it may use the other one, Codex
from Claude or Claude from Codex, and that makes the skills with a model matrix use it
too ("лучше это одним скиллом"). The name `cross-agent` was accepted ("название ок").
Of what it means in a matrix, reviews on the other agent or the agent's own choice per
job, the developer took the first ("да. давай так"): the code is written here, the
reviews go to the other agent. `develop-task` maps it to `--vendor cross`;
`review-task` sends its two specialists, the fresh diff pass, and the verifiers;
`develop-draft` its final `draft-review`, which `dispatch` now accepts with the model of
develop-draft's matrix; `trim-diff` its `code-simplicity-review`. In the Claude app a
message holds a second command when text comes first ("работает если я пишу сначала
что-то а потом скилы"): `UIB-123 /develop-task /cross-agent`.

## A technical plan in the scope, and two plans before preflight (2026-11-28)

The developer found the UIB-6767 scope weak on how the task would be built: "мне не
хватает чтобы агент описывал какие части системы должны быть изменены (но не прям
дотошно), нужна ли миграция и какая и зачем". The canonical scope left mechanisms and
subsystems out on purpose, and migrations were one line under Out of scope. Now the
scope has a Technical approach: parts that change, data and migrations,
configuration, contracts, rollout ("вроде ок").

Asked why brainstorm is needed if develop-task invents its own plan anyway ("кажется
что с этим могут получиться разногласия"), the developer chose two agents over taking
the scope's plan as is: "одного на придумать план по требованиям а другого на анализ
апроуча. и потом сравнивает их", because "если придумать заново то найдутся новые
места которые могли бы быть лучше/важнее". A difference on one of the five points goes
to the developer before preflight; code-level ones are taken and listed. It runs
whenever the requirements carry a Technical approach, also from a scope saved in the
ticket by an earlier brainstorm: "задача может быть без брейншторма, но в тикете
может лежать скоуп который сделал брейншторм". Fast skips it.

The Technical approach was meant for the chat, not only the file: "я хотел чтобы этот
техникал апроач в каком-то простом виде писался ответом в чат... файл я очень редко
хочу открывать". How it will be done in the chat report now opens with its five
points, one plain line each.

## post-scope (2026-11-28)

The developer wanted a command that puts a scope into its ticket without saying where
and how each time ("нужен еще скилл /post-scope... чтобы я не писал куда и как скоуп
агенту записать"), posting to the ticket, or elsewhere only when named. For UI Bakery
they preferred a file over the description ("мне кажется что лучше файлом все таки"),
within develop-please's rules: all Linear text in English, and the team's issue format,
where long detail is linked. So the whole scope is the ticket's Linear document
`Scope`, and, as the developer added ("мб стоит еще сделать в нем чтобы описание
тикета правильно подгонялось"), the description is fitted to Problem, Solution, Scope
and decisions with a link to it. develop-task reads that document as part of the
requirements.

With `cross-agent` and `develop-task`, the Final Review runs as two reviews, one per
vendor: "чтобы в конце ревью которое шло отдельно — оно шло не от 1го агента а от двух
от разных вендоров". Their findings are merged into one fix round, and the second
review is two again.

## A brainstorm report that explains (2026-11-30)

The developer, about the autopilot report for UIB-6751: "я читаю что мне чат написал и
я нихуя не понимаю как будет это работать, что нужно сделать, почему именно такое
решение. и еще куча других вопросов у меня. просто вода одна написана", and asked to
rethink the skill: "мне кажется что можно сделать в разы лучше".

Found in that report and in the skill: the mechanism was one clause ("чтение, которое
само различает старый и новый формат") because How it will be done was "one line per
point… the detail stays in the file"; the ways that were dropped were never named,
since autopilot compares approaches silently; more than twenty names stood with no
explanation (`#7721`, `..._OLD`, "проход", "метка"); and Verdict, Scope, Checked and
not checked, and Suggestions took 28% of the text. Three earlier changes had each made
the report shorter. What the developer had understood on the first read was a
re-explanation after "не понял, давай попонятнее": the problem, the proposal, and the
decisions, in running text on one example.

The developer's answers to the proposal and to a rewritten sample:

- the sample's Proposal was "ну вот ок", but "я только не понимаю в этом описании
  откуда будет браться рандомный вектор и как он будет браться при расшифровке";
- of "Фоновый проход писать не надо. Он уже есть в PR #7721…": "эту строку я тоже не
  понимаю"; of "Отметка устарела бы после восстановления базы из копии": "это строка
  тоже ничего мне не говорит";
- "формат мб можно подогнать еще к тому как review-task делает";
- a line about the text itself ("Факты только из того чата…") was "тупая";
- making autopilot the default was turned down: "причем тут auto? это финал что выдает
  скилл он должен быть в двух режимах".

So both modes stay as they were, and what changed is the text for the developer:

- a section Explaining, for every message, checkpoint, and report: one example through
  the text; for each new thing, who makes it, where it is kept, and who reads it; what
  a thing from elsewhere is before a sentence leans on it; a conclusion with its reason
  as a concrete case; no line about the text or the process;
- the report follows `review-task`: What the task is, Why it is needed, How it will
  work, Verdict, Needs from you, What has to be done, Why this way, Checked and not
  checked, Details, Suggestions. Configuration, Contracts, and Rollout appear only when
  they apply; Migration always, as asked on 2026-11-28;
- a new role `first-read-check` reads the draft with only the task in one line, answers
  the developer's questions from the text, and lists what it could not; the author
  fixes that before sending. Tried on the UIB-6751 report by hand first: it marked "how
  will it work" and "why this approach" as partly answered, and in the rewritten sample
  it named the two gaps the developer then asked about.

The agent's own choices, not the developer's words: the names of the new sections, the
questions of the check, and its model (Terra medium, Sonnet on Claude).

A trial on a copy of the UIB-6751 chat, which wrote its report again from the new
skill: 19,200 characters against 8,900, of which the first three sections are 7,200.
The three lines the developer had not understood were explained in it. The check took
30 seconds and the fixes after it 85; the report grew from 17,400 to 19,200 on them,
so the skill now says that the check removes stops and must not grow the report. The
developer saw the numbers and chose to roll it out as it is ("Да, раскатывай"), with
the length to be tuned on the first live reports.

The same day, from a run's Suggestions ("второе норм"): the UI Bakery notes give the
recipe for the vulnerability scan tests in `.github/scripts`. The first one, about a
pull request branch held by another chat's working copy, was left: it asks to change
the team's develop-please.

2026-12-01, two more from a brainstorm run's Suggestions, passed on by the developer:

- the skill named the models of its checks but not the command, and the run had to
  collect `--profile`, `--model`, `--effort`, and `--reason` from `agent-runner.md` and
  its notes. Repository and practice research now gives the whole `dispatch
  --no-manifest` line. Run once as written: it started `claude-sonnet-5-5` at high;
- the scope file went to the chat's working copy, which is removed with a read-only
  chat, so the run kept a second copy in the main folder. The skill now writes one file,
  to `.agent-reports/` of the repository's main folder, when the chat works under
  `.claude/worktrees/`.

## Russian the way developers say it (2026-12-01)

The developer: "заебало что агент пишет слово "выкладка", это релиз блять, и "откат" или
как,тоже ебота. есть может каие-то скилы чтобы агент на русском адеватно говорил не
перводя каждое лсово а используя англицизмы?"

No ready skill fits: the plugin catalog has one for Russian interface copy, and a skill
loads only when a chat calls it, while this has to hold in every message. So it is a rule
in the global rules, next to the one that keeps the product's names untranslated.

What the agents wrote in three weeks of chats on the VM, as counts of words in their
Russian text: «выкладка» 117 against «релиз» 470 and «деплой» 124; «откат» 236 against
rollback 20; «слияние» 129 and «влить» 162 against merge and «мерж» 787; «сборка» 418
against «билд» and build 748; «журнал» 106 against «лог» 887; «рабочая копия» 81 against
worktree 266. So an agent uses both, and the rule picks one. The developer's own
messages have «релиз», «мерж», «билд», «лог», env, «инстанс», credentials, and «ветка»,
«тикет», «стенд» in Russian.

The rule names the pairs and says the list is not complete, and that words a team does
say in Russian stay. Trial: one small task, notes in English and the request in Russian,
written twice by `claude -p` on Opus before the rule and twice after. Before: «откат» 7,
«сборка» 6, «переменная окружения» 1. After: «откат» 1, the other two 0, rollback and
«роллбэк» 8, «билд» 6. The first wording gave «сделать rollback» for the verb and left
«откатить» five times; «роллбэкнуть» took it to one.

## A review runs the change's own tests (2026-12-01)

The developer: "давай в ревью скилл добавим еще требование что есть e2e или тесты не
видно что прогонялись то. он сам их прогонит. а то вот сейчас в ревью одном написано
"e2e нигде не прогонялся ни на ci ни в пре и я сам тоже не прогнал""

The review was UIB-6809, started by the "my review" trigger. Its report said under Not
checked that the new e2e test ran neither in CI, where the Hetzner preview had failed,
nor in the review, and gave the commands for it. Nothing stopped the run: a trigger's
review has `no_writes`, which allows tests and stands, and 7 of 105 review chats of the
last three weeks ran e2e with the stand script. What held it back was the skill: "run
only missing focused validation that can change confidence", "ask before any expensive
action", and the PR's sentence "passed locally with the fix".

review-task now has the section Tests of the change: every test the change adds or
changes needs a passed run on the head that the reviewer can read, and with none the
review runs the test itself, at every depth and without asking. A green CI job that
does not run the test and a sentence that it passed are named as not such a run. A
recorded run with its command, commit, and result still counts, so a development run's
own evidence is not run twice. The UI Bakery reference got the command for one e2e test.

Tests the change does not touch stay under the old rule of step 5.

Trial: a copy of the UIB-6809 review chat, forked with only Read and Write, was told
that the skill changed and asked what the review would do differently. It answered that
it would take a stand for `bakery workbench back datasource`, run the new test alone
with the stand script in the background, and report the result under Run in this
review. No test was run in the trial itself.

### 2026-12-01: a stand was stopped while its chat still worked

Found while running the UIB-6809 e2e test by hand on the VM. The stand was taken by one
script and used by a second one; a minute after the first script ended, the watching
service stopped the stand ("the chat that took it has ended"), and the e2e run ended
with exit code 143.

`_owner` in `agent-runner/project_stands.py` took for the chat the nearest process above
`stand take` whose whole command line had "claude" or "codex" in it. The home folder on
the VM is `/home/codex-ivan`, so the shell that ran the command matched first. A probe
on the VM showed it: for `bash /home/codex-ivan/tmp/owner-probe.sh` the match was that
bash. The chats on the VM had met it too: their notes say that a stand taken in a Bash
call of its own gets killed, and they take the stand and run the check in one call.

Now only the program of a process counts: `claude`, `codex`, or Claude Code's version
file `.../claude/versions/<version>`, which is how Remote Control starts a chat. The
names were read from the processes on the VM.

### 2026-12-01: where the rule did not reach, and two words it missed

The developer: "ты делал правило чтобы не юзал перевод русский а использовал англицизмы и
термины — расширь это на все чаты глобально если так не сделано уже"

It was global already: `global/AGENTS.md` is `~/.claude/CLAUDE.md` and
`~/.codex/AGENTS.md` on the Mac and the VM. The same request in fresh chats in a folder
that is no project gave no translated word from Opus, Sonnet, and Codex on the VM and
from Sonnet and Codex on the Mac.

What the chats on the VM wrote after the rule, counted over their Russian text:

- 9 Claude chats that started after it: «выкладка» 0, «слияние» 0, «откат» in its forms
  11, «рабочая копия» 4;
- 6 Claude chats that were already running, five of them Remote Control chats: «выкладка»
  5, «слияние» and «влить» 11, «откат» 3. Claude Code loads the user's CLAUDE.md at launch
  and again from disk after a compaction (its memory and context-window pages), so such a
  chat keeps the old rules until then;
- 9 Codex chats: none.

Three changes:

- the hook that speaks with every message now repeats the rule in one line. Its script
  is read on every message, so it reaches a chat that is already running;
- «откатить» stood for "revert", for which the rule gave no word, and «рабочая копия»
  came from "working copy" in the skills and in the lines the scripts print. The rule
  now names «ревертнуть» and «роллбэкается», and those texts say worktree;
- after that Opus wrote «ревью-ран», so «запуск» and «прогон» joined the words that
  stay Russian.

Trial, notes with "reverted", "rolled back", and "working copy", one answer each from
Sonnet, Opus, and Codex: before, «откат» in its forms 6 and «рабочая копия» 2; after, 0
and 0, «ревертнуть» in its forms 6.

## Agents answer a brainstorm autopilot (2026-12-01)

The developer asked for an autopilot where the questions of the interview are
answered not by the agent that wrote them but by other agents, "как общение со мной
но вместо меня агенты", and also on the other vendor.

- Technical questions go to the four practice reviewers, product questions to a new
  read-only role, `developer-stand-in`, whose packet holds the ticket, its comments,
  neighbouring tickets, and the developer's past decisions. Nothing waits for the
  developer: a question the answers do not settle takes the recommendation and goes
  to Needs from you as "I took X; otherwise Y".
- Models: Luna for a lookup, Terra high for a decision, Sol high for a hard one, and
  the stand-in always on Sol high, since its answer replaces the developer's. The
  developer suggested one tier lower for the pool; the trial below could not tell
  the two apart.
- Under `cross-agent` the pool and one stand-in run on the other vendor and a second
  stand-in here; a question the two stand-ins answer differently always goes to the
  developer.

### 2026-12-01: the trial saw the future

Two VM chats where the developer corrected an autopilot result afterwards were
forked at the point before the result: UIB-5567 (internal ids in the `whoami`
answer) and UIB-6764 (the PR should have gone to `cloud`). Each ran four ways:
the current skill, the new one with the matrix, one tier lower, and under
`cross-agent`.

- The answers leaked what happened later. A worktree of the repository shares its
  git history, so `git log --all` showed the merged PR; Claude jobs in a worktree of
  `~/uibakery` read that project's memory, which already held the correction. A
  second round with `git archive` copies and no reads of `~/.claude/projects` was
  stopped at the developer's request, to save usage.
- What still holds: the current skill now asks about internal ids by itself, and
  it said nothing about the base branch of UIB-6764.
- The developer will try the new autopilot on a real task instead.

## Stands wait in line (2026-12-01)

Two chats on the VM each waited hours for a stand. `stand take` was no queue: every
waiting chat checked the free memory every 30 seconds, and whoever saw enough first
took it. A large request, such as `automation` with its 6 GB, could be passed again and
again by smaller ones that came later, and a chat whose `stand take` gave up after eight
minutes lost its turn.

- `stand-queue.yaml`, next to `stands.yaml` and under its lock, holds the chats in line
  in the order they asked. Only the first in line may start; the others wait behind it.
- A place is kept five minutes after its last check, so a chat that runs the same
  command again keeps it; a place whose chat ended, or that nobody checks, lapses.
  `stand done` leaves the line.
- A waiting `stand take` and `stand list` show the place in line and who is ahead.
- No backfill: a small stand that would fit waits behind a large one. The developer
  asked for a real queue, and letting smaller stands pass is what kept the large one waiting.

