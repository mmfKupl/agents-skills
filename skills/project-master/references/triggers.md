# Triggers

A trigger is a YAML file that says "when this happens to a ticket, start that". A
script on the machine reads the tracker with no model and starts a chat for each
match. This file holds the format and how to show triggers to the developer.

## Where triggers live

- Ready triggers come with the skills: the `triggers` folder next to this skill's
  `SKILL.md`.
- Triggers made on a machine live in the `triggers` folder of the project files
  (`agent-projects init` prints the folder as `home`). One of these wins over a ready
  trigger with the same name.
- A trigger names no project. A project turns triggers on:
  `agent-projects project triggers <project> --on "<name>"`, and `--off`.

## Commands

- `agent-projects trigger list`: every trigger on this machine, in plain words, with
  the projects that have it on.
- `agent-projects trigger list --project <project>`: the same, split into `on` and
  `off` for that project.
- `agent-projects trigger check <file>`: whether the script accepts a file, and how it
  reads it.

## Format

```yaml
name: my review
about: "a ticket was moved to In Review for you by someone else: a check picks the review by the change"
on_any:
  - source: linear
    event: status_changed
    to: In Review
    assignee: current_user
    actor: not_current_user
    skip: ticket_taken_in_current_env
    else: review
  - source: linear
    event: comment_added
    ticket: reviewed_in_current_env
    author: current_user
    prefix: "my-review:"
    then: own_request
  - source: linear
    event: comment_added
    ticket: reviewed_in_current_env
    author: not_current_user
    skip: agent_comment
check:
  model: haiku
  effort: low
  prompt: |
    Answer with exactly one outcome.
    The ticket was moved to In Review: read "The change" and pick the review.
    Judge by what a mistake would cost, never by the number of lines, and go
    by the changed paths: a word in the ticket picks nothing.
    - review_small: a mistake would be seen at once and hurts little;
    - review_deep: the paths show a costly area as the main body of the change;
    - review: everything else, every doubt, and when "The change" is absent,
      could not be read, or lists no files.
    A comment came in: read it and the last review report.
    - author_fixed: the author says the points are fixed, or new commits came;
    - author_replied: the author answers the points, and no new commits came;
    - noise: thanks, status chatter, bots, agent reports.
run:
  review:
    command: /review-task {ticket}
    model: opus
    second: neon
    effort: high
  review_small:
    command: /review-task {ticket}
    model: opus
    effort: medium
  review_deep:
    command: /review-task {ticket} hard
    model: fable
    second: carbon
    effort: high
  own_request:
    prompt: Do what the developer's request asks, within what this chat can do.
    model: sonnet
    effort: medium
    access: notes
  author_fixed:
    prompt: Report which review points the author closed. Open no pull request, post nothing, and move no status; tests and a stand are part of this check.
    label: the author's answer
    model: sonnet
    effort: medium
    access: no_writes
  author_replied: line
  noise: skip
```

Two fields hold the trigger's own words for the developer. The project chat shows
them as they are, so write them in English, as all the script's words:

- `about`: the trigger in one line, for the list of triggers in the state of a
  project. Without it the script describes the trigger from its conditions, in
  English.
- `label`, in a run: how the step is called in a line about a ticket, such as
  "review is going". It stands before words like "is going" and "report is ready".
  A run with a `command` needs none when `messages.yaml` next to the project-master
  skill has words for its skill.
- `status`, in a run: a shorter name for the state of a project, such as "author reply check"
  before "running". A run with a `command` needs none: `review-task` is "review", and so on.

- `on_any` lists events. **Any one** entry fires the trigger. Inside one entry
  **every** field must match. The script checks these fields itself, with no model.
- An entry is one of three kinds:
  - `source: linear`, `event: status_changed`: needs `to`, a status name. Optional:
    `from`; `assignee` and `actor`, each `current_user` or `not_current_user`;
    `skip: ticket_taken_in_current_env`, which leaves out a ticket that a chat on this
    machine already works on. A chat that took the ticket more than 12 hours ago does
    not count: one that died never releases its record.
  - `source: linear`, `event: comment_added`: a comment in Linear.
  - `source: github`, `event: pr_review_or_comment`: a review or a comment on the
    ticket's pull request. The ticket names it by an attachment in Linear that is one, and
    with none, by a link to one in its description; of several, the first open one is read.
    With none open, the first attached one is read, and none that only the description links.

  The two comment kinds need `ticket`: `reviewed_in_current_env` (a review of the
  ticket is on record on this machine) or `worked_on_in_current_env` (a chat here
  planned or developed it). Optional: `author`, `current_user` or `not_current_user`,
  whose comments count; `prefix`, such as `"my-review:"`: only a comment that starts
  with it counts, whatever its case and the spaces around it, and the text after it
  goes to the run as the developer's request. Optional: `skip: agent_comment`, which leaves out what no
  person wrote for a reviewer: a comment that starts with the name of an agent's
  skill, such as `$develop-please:`, a command for a bot, such as `/e2e-preview`, and
  anything a bot posted.
- `then` names the entry of `run` that the event starts. An entry with no `then`
  goes to `check`. A comment entry with `then` ignores comments written from the
  current user's own account: with no check, nothing tells the developer from an
  agent that posts under the same account, and a run that comments would start
  itself again. The exception is an entry with `author: current_user` and a
  `prefix`: no agent writes the prefix, so it is the developer's request. Such an
  entry needs the prefix.
- `else`, in a status entry with no `then`, names the entry of `run` that starts when
  the check fails or answers with no outcome of the trigger. Nobody is told of a check
  that failed, so without `else` such a move starts nothing. The check may pick that
  run too.
- `check` is a short job on a cheap model. It gets the event, the ticket, its status
  history, the ticket's record on this machine, and the last report, and answers with
  exactly one outcome. The outcomes are the entries of `run` that no `then` names;
  the prompt says what each means. One check sorts every entry with no `then`, so
  when a move and a comment go to it, the prompt says which outcomes belong to which
  event.
- The check has no network, so the script reads what it needs and writes it into the
  check's packet. For a status entry that is "The change": the number of the ticket's
  pull request, its target branch, how many files changed, the lines added and deleted,
  and up to 60 changed paths, the largest first, each with its lines (`path (+a/-d)`).
  All of it comes from the diff of the pull request's head against the merge base with
  its target branch as it is now, which GitHub's compare gives, and never from the pull
  request's own counters: those can count a merge of the target into the branch as the
  change. GitHub gives at most 300 files of a diff, and then the packet says "at least
  300 changed files" and counts the lines of those only. GitHub also gives no lines for
  an empty or binary file, for a file that was only renamed, and for every file once
  the diff is too large: such a path reads `(renamed)` or `(size not given)`, those
  paths keep up to half of the 60 places after the sized ones, and when any size is
  missing the packet says that the line totals are partial. The paths say what the
  change touches; the prompt should pick by what a mistake there would cost, not by
  the numbers, should ask for the costly area to be the main body of the change in the
  paths and not a word of the ticket, and should send a doubt to the ordinary run, not
  to the costly one. When the ticket has no pull request, has only closed ones attached or
  names several open ones, GitHub cannot be read, or the
  diff has no files (the head is already in the target), the packet says so in one line
  and the event goes to the check anyway, so the prompt names the outcome for that
  case. A ticket that the developer sends from the project chat has no "The change" at
  all, so the prompt names the outcome for that too. For a comment entry it is "Code since the
  last review": the pull request's newest commit and whether it came after the last
  review report.
- Several runs may call the same skill, as the three reviews above do. Put the
  ordinary one first: a step the developer asks for in the project chat takes its
  model and effort from the first run of its skill.
- `run` holds one entry per outcome. `command` is a skill call and `prompt` is plain
  instructions; `{ticket}` becomes the ticket's id. `model` and `effort` are separate
  fields. `skip` means: record one line and start nothing. `line` also starts nothing,
  and shows one line in the news with no notification, for an event the developer
  should know of but need not act on.
- `access` in a run is what it may do. Nobody approves a tool call in a run, so each
  level is a hard limit of Claude Code:
  - `no_writes`, the default: anything on the machine, such as tests and stands, but
    no `git push` or `commit`, no `gh` command that writes, no `gh api`, and no
    Linear tool that writes;
  - `notes`: read the code, the ticket, and the pull request, and write only in its
    worktree and the project files. The tools that change files are not there,
    and Bash runs in Claude's sandbox. It needs a Claude model;
  - `full`: everything, for a run that must push or comment.

  Antigravity (`agy`) runs `full` and `no_writes`. Its `no_writes` denies the tracker's
  tools that write through `--settings` `permissions.deny`; `git push` and GitHub writes
  stay enforced only by the prompt there (whereas Claude Code enforces all of `no_writes`
  and `notes` via CLI rules). A run the developer asks for in the
  project chat gets `no_writes` for `review-task` and `brainstorm-task`, and `full`
  otherwise.
- `vendors: [gemini, claude]` at the top of a trigger is an optional order of vendors,
  the one to prefer first; they are `claude`, `gemini` (Antigravity) and `codex`, whose
  chats are untested and refuse `no_writes`. With it
  a run's `model` and `effort`, and the check's, are written as Claude's (`opus`, `fable`,
  `sonnet`, `haiku`), and each event goes to the first vendor of the order that can hold
  its chat (Codex holds none to `no_writes`, so it gets no review or brainstorm) and has
  at least the reserve of its usage limit left, on that vendor's peer of the model at the
  same effort: Fable is Carbon (at `high`, since Carbon has no `xhigh`), Opus is Neon,
  and Haiku and Sonnet are Helium; on Codex Haiku is Terra at `low`, and Sonnet, Opus and
  Fable are Astra at `medium`, `high` and `xhigh`. A vendor whose limits cannot be
  read, or that has reached its limit, is skipped, never taken for full. With no vendor
  that qualifies the event is held, as under the reserve below. The check follows the
  same order, and is not held. A run the developer sent on (`watch add --trigger`,
  `watch start`) has no reserve but still takes the first vendor of the order. A run that
  is not one of a pair, failed, and is sent on again (`watch start`) goes through the order
  anew and passes over a vendor that has reached its usage limit while another one can take
  it. A run with
  `access: notes` stays on Claude, because only Claude can be held to it. Without `vendors`
  everything works as before.
- `pick` at the top of a trigger with `vendors` is optional and says how its runs spread
  over the order: `first`, the default, is what `vendors` above says; `alternate` gives
  the runs to the vendors in turn; `random` starts each run from a vendor chosen at
  random. It needs at least two vendors. Under `alternate` the script remembers, for each
  project, the vendor the trigger's last run went to, and the next run goes through the
  order from the vendor after it. The rest is as with `first`, over the order started
  there: a vendor that cannot hold the chat, has reached its limit, has less than the
  reserve left or limits that cannot be read is skipped, the next one takes the run, and
  with none the event is held. The vendor that really took the run uses up the turn, so
  after a skipped vendor the next run tries that vendor again. A run with `second: true`
  starts from the picked vendor and has its second review on the next one. The check is
  not spread: it follows the order from the first vendor. The turn is used when the run is
  given its vendor, so a run that was queued and then dismissed, or that failed to start,
  has used its turn. A run the developer sent on (`watch add --trigger`, `watch start`)
  follows `pick` too, with no reserve; under `pick` it passes over a vendor that has
  reached its usage limit while another vendor of the order can take it. A step the
  developer asks for in the project chat with a skill call (`watch add`) and no model or
  agent named takes its turn in the first trigger on in the project that runs its skill
  and has `pick`: it is that trigger's first run of the skill, on the vendor's peer of its
  model, sent on like the runs above. With no such trigger it goes to Claude, on the model
  the first trigger that runs the skill names. A model the developer named decides
  (`--model`), and so does an agent they named (`--vendor`): neither takes a turn.
  Both reviews of `watch add --pair` and the run that compares a pair are not spread.
- `second: true` in a run of a trigger with `vendors` is a second review on the next
  vendor of the order after the first that has the reserve left, on the same Claude-named
  model mapped to that vendor, as one pair, as `second` below says. When no such vendor
  qualifies, the run goes alone and says so: the event has one line that the second
  review was skipped for limits. A trigger with `vendors` takes only `second: true`, and
  a trigger without them only a model.
- `second` in a run is a second model, such as `second: neon`: the run starts twice at
  once, on `model` and on `second` at the same effort, as one pair. Neither run reads
  the other's report, and once both are in, a third run compares them, as
  `$cross-review` says; the developer hears of the pair when that run is in. It must
  be another model than `model`, of Claude or of Antigravity. It is for a review: two
  runs that write would write the same thing twice. It costs a second run and the
  comparison on every event. A pair never waits for a second review on another agent
  than the first and never starts it again: when that agent's usage limit stops it, or
  it fails for any reason, such as a missing command or a sign-in, it is over, no other
  model takes its place, and no comparison runs. The first review is then told as a
  single review, as soon as it is in, with one line that says why it has no second
  one. The first review, and a second one on the same agent, still wait for the limit
  of their own agent to end.
- `quiet: true` in a run means that the project chat is not told when the run ends,
  for a run that only records something. A run that fails is always passed on.
- Runs whose `command` calls `review-task`, `brainstorm-task`, or `develop-task` always
  execute through `agent-review`, `agent-dev` or `agent-brainstorm start --headless` (their
  schemes, which record `run.yaml` and `steps/` in the run folder): they perform zero-LLM context prefetching, honor `vendors:` and the 15%
  usage reserve across Antigravity and Claude Code, and file their report into the
  project automatically. Scheme runs do not support Claude-only `access: notes`, and a
  `develop-task` trigger run requires explicit `access: full`. Plain `prompt:` runs and
  paired `$cross-review analyze` runs execute as headless chats.
- Model names: `haiku`, `sonnet`, `opus`, `fable`, or their Antigravity names `helium`, `hydrogen`, `neon`, `carbon`. The name decides which application runs the chat. Effort is
  `low`, `medium`, `high`, or `xhigh`.
- Never write bare `Start nothing.` in a prompt whose run checks code: a run read it as
  "run no tests" and closed review points by the diff alone. Instead state explicitly what
  it must not do (for example: `Open no pull request, post nothing, and move no status;
  tests and a stand are part of this check.`). A run works with approvals off, because
  nobody is there to approve; its `access` is what limits it.
- The script refuses a whole file that has anything it does not read, so that a
  misspelled condition never widens what a trigger starts.

How the script judges an event:

- A status entry is judged by where the ticket is now: it is in the entry's status,
  and the move that put it there fits the entry. One move counts once; a ticket that
  leaves the status and comes back counts again.
- A ticket created in the status right away has no move on record. Its creation
  counts as the move, and its creator as the one who made it.
- A comment counts from the moment its trigger was turned on, and only for an open
  ticket. The comments that came in since the last reading of a ticket are one event,
  so a discussion starts one check and one run, not one per message.
- The first reading after a trigger is turned on, the first after a pause, and the
  first after the conditions of a trigger that is on were edited, start nothing: what
  matched is held for the developer.
- On a pull request, only people of the repository count (owner, member,
  collaborator), not any GitHub account.
- A file that is refused does not fall back to an older file of the same name.
- With less than 15 percent of an agent's usage limit left, a run on that agent does
  not start by itself: after the check its event is held for the developer, who is
  told what would have started (with `vendors`, when no vendor of the order has the
  reserve left or readable limits). A trigger cannot change this; `agent-projects watch
  reserve <percent>` does, for the whole machine.

## Showing triggers to the developer

When the developer asks which triggers there are or which are on, run
`agent-projects trigger list --project <project>`, or without `--project` outside a
project chat, and answer in this form, in the developer's language. Turn the `when`
lines and what they start into plain sentences. Do not print the YAML, the field
names, or the keys of outcomes: say "the author answered", not `author_answered`.
`starts_directly` is what an event starts with no check; `check.outcomes` is what the
check may pick, and nothing else.

```markdown
**On in <project>**

**<name>**
- When: <each `when` line as one sentence, one per line>
- Starts: <what starts directly, with model and effort; then, for events that go through the check, each outcome in words and what it starts>

**On this machine, off in <project>**

**<name>**: <one sentence: when it fires and what it starts>. <ready | made on this machine>; on in: <projects, or nowhere>.
```

A trigger that is off gets its one sentence and no more; the developer asks when
they want the rest. Write `none` under a heading that has nothing. Without a project, use one heading,
**Triggers on this machine**, with the long form for each trigger and a last line
`On in: <projects, or nowhere>`. Add the `problems` of the answer in one line each,
and a trigger that is on but has no file. Leave out file paths unless the developer
asks where a trigger is.
