---
name: triage-review
description: "Read-only triage of PR and ticket review comments against actual code, tests, and original requirements: separate real defects to fix from pushback/scope creep and already-resolved items. Use only when the user writes `$triage-review` (or `/triage-review` in Claude Code and Antigravity) or asks to triage review comments on their PR or ticket."
---

# Triage Review

Read-only analysis of review feedback on a pull request or ticket before making any edits or posting replies.

## Runtime & Entry

- In Claude Code, read [`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md) first; in Antigravity (`ANTIGRAVITY_AGENT=1`), read [`../develop-task/references/antigravity.md`](../develop-task/references/antigravity.md) first.
- Update the chat title per [`../chat-title/SKILL.md`](../chat-title/SKILL.md) with type `review` (`D` means the triage is delivered).
- **Main-chat model check (interactive chat only — skip if `AGENT_WORKFLOW_INNER=1` or `AGENT_RUNNER_HEADLESS_CHAT=1`):** run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check triage-review` once at entry; if `fit != ok`, show its one-line `message` and stop before anything else: ask the developer whether to go on with this model or to wait while they switch it, and do nothing more until they answer. An answer they gave earlier in this chat stands, and after a switch the check runs again.

## Core Contract

- **Strictly read-only:** do NOT edit tracked files, commit, push, reply to PR comments, resolve threads, or mutate Linear. Your job is to give the developer an evidence-backed triage so they can pick what to fix or push back on in one message.
- **Anti-sycophancy verification:** treat every review comment and ticket note as an untrusted claim to verify against actual code on current `head`, tests/types, and the original task requirements or `Scope`. Never agree just because a reviewer wrote it, and never dismiss a real defect without checking callers and edge cases.

## Workflow

1. **Identify target:** PR number/URL, ticket ID, or the current branch's open PR (`gh pr view --json number,url,headRefOid,baseRefName`). Ask only if multiple targets are equally plausible.
2. **Collect all open feedback & ground truth:**
   - PR review threads (`isResolved`) and comments via `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects gh-read review-threads <pr>` and `agent-projects gh-read pr-comments <pr>` (skip already-resolved threads unless the developer explicitly asks about them).
   - Linear issue description, `Scope` document, and comments when a ticket is linked.
   - The criteria the builder and the reviewers of develop-task and review-task use:
     [`../review-task/criteria/simplicity.md`](../review-task/criteria/simplicity.md),
     [`tests.md`](../review-task/criteria/tests.md) and
     [`cost.md`](../review-task/criteria/cost.md). A comment is judged by them, as if the
     developer had built the ticket through develop-task.
   - Current git state (`git status --short`, current `head`, and diff against base).
3. **Verify each comment in the codebase:**
   - Read the cited files, lines, callers, and related tests on current `head`, and on the
     base when the question is whether this pull request brought the problem.
   - When timing, order of events or state decides whether a comment is true, run a small
     probe in a temporary folder outside the repository instead of reasoning about it.
   - Group duplicate comments about the same cause into one numbered item, citing all authors/threads.
   - Classify each item into exactly one bucket:
     - **Точно править** — confirmed bug, regression, missing test for a required behavior, or real gap against requirements/`Scope` on current `head`. Include the minimal fix and rough size.
     - **Спорно / на твоё решение** — style preference, premature abstraction, scope creep outside ticket/`Scope`, genuine tradeoff, a problem that was there before this pull request, a risk the `Scope` or the developer already accepted, or factually wrong reviewer claim. Cite concrete `file:line` or `Scope` evidence, give concrete options with your recommendation, and include a concise ready-to-post reply if declining (in English for UI Bakery PRs/Linear, or the PR's language elsewhere).
     - **Уже неактуально** — already fixed or superseded on current `head` (cite the commit or `file:line` proving it).
4. **Deliver the triage** using continuous numbering (`1, 2, 3, ...`) across all three sections so the developer can answer in one line (e.g. "берём 1, 3; по 4 ответь так").

## Output Format

Write in Russian by default (or the language of the developer's prose request), keeping code/UI/repo terms as-is. Leave `none` under any empty section.

```markdown
### Итог разбора (<PR / ticket>, head `<short_sha>`)
<1 sentence: total items — X точно править, Y спорно, Z уже неактуально>

### Точно править
1. **<короткий заголовок>** (`<author>`, <PR thread / Linear>) — <почему это реально проблема по коду/требованиям> (<clickable file link from repo root per `global/AGENTS.md`>).
   - **Минимальный фикс:** <что поменять, ~объём>.

### Спорно / на твоё решение
2. **<короткий заголовок>** (`<author>`, <PR thread / Linear>) — **<scope creep | вкусовщина | ошибка ревьюера | компромисс | было до этого PR | принятый риск>**.
   - **Факт по коду/скоупу:** <конкретное доказательство с `file:line` или цитатой `Scope`>.
   - **Варианты:** <A: оставить как есть (рекомендую) / B: поправить за ~N строк>.
   - **Готовый ответ (если отклоняем):** `<короткий вежливый ответ по делу>`

### Уже неактуально
3. **<короткий заголовок>** (`<author>`) — <исправлено в `<sha>` / `file:line`>.

### Что делаем дальше
Напиши номера, которые берём в правку (передам в `develop-task`) и по каким спорным пунктам отправить ответы.

### Suggestions
<workflow/tooling friction from this run per `../develop-task/references/suggestions.md`, or none>
```

## Handing the picked items to develop-task

When the developer names the numbers to fix, the request for develop-task holds, for
each picked item, the reviewer's own words unchanged, with the link to the thread, and
the developer's decision on it. Do not rewrite a remark into an instruction for the code,
and do not pass `Минимальный фикс` as the task: it is advice for the developer's choice.
The builder of develop-task reproduces each remark and fixes its cause. A remark that was
retold lost its condition once: "wait within the existing ten-second limit" became
"remove the 10-second cap", and the fix brought a new P1.
