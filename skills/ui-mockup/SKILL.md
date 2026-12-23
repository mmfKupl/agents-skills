---
name: ui-mockup
description: "Build quick throwaway UI mockups in a disposable worktree (Storybook by default, or a local app stand when full app routing is needed), record screenshots and video of 1–3 variants or interactions, deliver them in chat (or into a brainstorm plan), and clean up without touching the working branch. Use when the user writes `$ui-mockup` (or `/ui-mockup` in Claude Code and Antigravity), asks to show how a UI could look, or from `brainstorm-task` for visual choices."
---

# UI Mockup

Show how a proposed UI change or redesign could look and behave **before** production implementation — using the product's real components, design tokens, and styles in a throwaway worktree, delivered as screenshots and short video.

## Runtime & Entry

- In Claude Code, read [`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md) first; in Antigravity (`ANTIGRAVITY_AGENT=1`), read [`../develop-task/references/antigravity.md`](../develop-task/references/antigravity.md) first.
- Update the chat title per [`../chat-title/SKILL.md`](../chat-title/SKILL.md) with type `draft` when invoked standalone (`D` means mockups are delivered and cleaned up). When called inside an outer skill such as `brainstorm-task`, keep the outer workflow's title and type.
- **Main-chat model check (standalone interactive chat only):** skip when `AGENT_WORKFLOW_INNER=1`, `AGENT_RUNNER_HEADLESS_CHAT=1`, or an `M` ceiling is active; otherwise run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check ui-mockup` once at entry; if `fit != ok`, show its one-line `message` and stop: ask the developer whether to go on with this model or to wait while they switch it, and do nothing more until they answer.

## Core Contract

- **No scheme:** this skill is an interactive loop with the developer around a running build, Storybook or the app itself: build a variant, show it, take the next tweak. It starts no runner jobs.
- **Disposable worktree only:** never edit the user's working checkout, never commit, never push, never open a PR, and never mutate Linear unless the developer explicitly asks to attach `[Mockup]` media to a ticket.
- **Lightest sufficient runtime first:**
  1. **Storybook (default)** for components, dialogs, drawers, side panels, toolbars, cards, tables, forms, empty/loading/error states, dark/light themes, or responsive tweaks. Fast startup, instant HMR across variants, zero backend/DB/auth overhead.
  2. **Local dev stand (full app)** only when the mockup depends on real multi-page routing, full app shell chrome, a builder canvas, or live backend flows that have no Storybook harness.
- **Shared-VM memory discipline:** on a shared machine where `~/agent-projects` exists, reserve the memory slot right before starting the server (`agent-projects stand take storybook ...` or the minimal Docker stand services) and **stop the server + run `agent-projects stand done` immediately after capture** so zero RAM stays held between turns.
- **Smooth video & crisp screenshots (two separate contexts — never mix):**
  - Capture **Retina PNG screenshots** (`deviceScaleFactor: 2`, including `locator.screenshot()`) in a dedicated browser context **without** `recordVideo`.
  - Capture **videos** using [`scripts/smooth-video.mjs`](scripts/smooth-video.mjs) (`recordSmoothVideo` + `cursor.hover` / `cursor.click` / `cursor.type`) in a separate context with `deviceScaleFactor: 1`, **zero `slowMo`** (`slowMo` turns stepped mouse moves and typing into ~1–4 FPS stop-motion), and **zero `locator.screenshot()` calls during recording** (element screenshots inside `recordVideo` resize the compositor and inject solid grey `#808080` strobe frames). The helper injects a visible smooth cursor + click ripple, trims the white page-load intro, and outputs constant-30fps H.264 `.mp4`.
- **Real component & directive fidelity (never fake standalone HTML):** mount the **real repository component** inside its actual host/sibling context (including real UI-kit/Nebular directives like `nbButton`, icons, theme classes, and neighboring controls) whenever a Storybook story or component exists. Synthetic standalone HTML/CSS mockups hide directive-driven layout behavior (for example, replacing `<nb-icon>` inside `nbButton` removes `.icon-only` and stretches a square button into a wide rectangle!).
- **Self-check & geometry check before presenting:** open every captured PNG screenshot yourself (`read_file`) and compare it side-by-side against neighboring controls and the `before` state (aspect ratio, button width/height, padding, border-radius, hover/active states, alignment — never rubber-stamp a screenshot just because the element rendered!). Assert in Playwright that in-place state transitions (idle -> hover/active/recording/loading) do not cause unintended `boundingBox()` width/height jumps, and sanity-check each `.mp4` with `ffprobe` (valid H.264 stream, non-zero duration) before sending it to the developer.

## Workflow

1. **Define 1–3 concrete variants and states:**
   - Read the request, ticket, or brainstorm context and inspect the target component, styles, and nearest existing `*.stories.ts` in read-only mode first.
   - Choose 1 focused mockup or 2–3 materially different visual variants (for example, `Variant A: inline toolbar` vs `Variant B: popover panel`), plus the states worth seeing (`before` if changing existing UI, default, open/hover/active, narrow width, or dark/light). Ask one brief question only if the visual target is completely unclear; otherwise build the clearest 1–2 variants right away.
2. **Create a disposable detached worktree (or `git archive` export):**
   - Create it outside the repository (`git worktree add --detach /tmp/ui-mockup-<slug>-<pid> <ref>`, using `origin/<base>` or `HEAD` when prototyping on top of a local branch). When worktree creation is disallowed (e.g. Claude `--worktree` or Project Threads), export `<ref>` with `git archive` into `/tmp/ui-mockup-<slug>-<pid>` instead.
   - Reuse installed dependencies via symlink ONLY after verifying the donor's installed `.package-lock.json` matches the disposable checkout's `package-lock.json` (scan `git worktree list --porcelain` if the main checkout is stale; run `npm ci` only when no matching donor exists).
   - Use real repository components, icons, and design tokens — avoid unstyled placeholder HTML unless explicitly asked for a wireframe.
3. **Reserve slot, prototype, and capture while warm:**
   - Reserve the shared-VM slot (`agent-projects stand take ...`), then start Storybook on an unused port (narrowing Storybook's `stories` config in the disposable worktree to the 1–2 relevant story files when supported so startup stays fast) or the minimal local stand.
   - Capture `before` first when altering existing UI, then apply Variant A, wait for HMR / clean render, capture crisp 2× PNG screenshots (no `recordVideo`) and a smooth H.264 `.mp4` walkthrough via [`scripts/smooth-video.mjs`](scripts/smooth-video.mjs) (~5–15 s showing smooth cursor glide, hover transitions, clicks, and typing), and save `git diff > <scratch>/mockup-variant-a.patch`.
   - Reuse the warm server via HMR for Variant B / C without restarting it, saving each variant's `.patch` in scratch.
   - **Tear down immediately after capture:** kill the dev server process group and run `agent-projects stand done` right away (always in a cleanup block / trap so errors never leak processes or slots).
4. **Iteration and cleanup lifecycle:**
   - **Standalone interactive chat:** once the server is stopped (`0 MB` RAM), you may keep the lightweight disposable worktree on disk while actively iterating on follow-up tweaks ("сделай кнопку синей и покажи ещё раз"); remove it (`git worktree remove --force <path>`) as soon as the user finishes or chooses a variant.
   - **Called from `$brainstorm-task`:** remove the disposable worktree right after capture; keep only the copied media and optional `.patch` visual reference in scratch.
   - Remind the developer if they pick a variant that `.patch` is throwaway visual reference for `$develop-task`, not production code to apply blindly.
   - **Post-brainstorm Scope sync:** when iterating on mockups after a `brainstorm-task` run and the developer chooses or tweaks a variant, update the filed `.agent-reports/...-scope.md` (and `run.dir/scope.md` if present) immediately in that turn before `$post-scope` or `$develop-task`.
   - **Transition to implementation:** when the developer picks a variant and asks to implement it («реализуй», «делаем вариант А» — even without writing `/develop-task`), immediately remove the mockup worktree and load/run [`../develop-task/SKILL.md`](../develop-task/SKILL.md) end-to-end (its scheme runs `review`, `push`, `final-check`, and `closeout`) — never hand-edit, push to the PR, and stop while CI is still running.
5. **Deliver media where the developer sees it:**
   - **Antigravity IDE:** copy final PNGs and WebM/MP4 videos into `<appDataDir>/brain/<conversation-id>/ui-mockups/<slug>/`. Present the screenshots inline in a markdown artifact (using a ````carousel```` for variants or `before` → `after` comparisons, embedding only files copied into `<appDataDir>/brain/<conversation-id>/` by absolute path) and link the artifact + video files in chat.
   - **Claude Code desktop / Remote Control:** deliver via `SendUserFile` (desktop) or a private HTML `Artifact` with `<img>` and `<video controls>` (Remote Control phone, per [`../project-master/references/hosts.md`](../project-master/references/hosts.md)).
   - **Linear (only if explicitly asked):** upload with `prepare_file_upload` and mark every caption clearly as `[Mockup]` so it is never confused with shipped behavior.
   - **Called from `$brainstorm-task`:** return the delivered media links/artifact path and variant summary so `brainstorm-task` embeds them directly in its final report (`### Problem and how it will work` / `### Why this way`).

Never paste unrendered scratch paths as the sole output when the host can display images or artifacts.

## Repository Specifics

In the UI Bakery monorepo, read [`references/ui-bakery.md`](references/ui-bakery.md) for the exact Storybook commands, narrowed-story fast start, Playwright iframe capture, `agent-projects stand take storybook`, and local Docker stand fallback.

## Output Format (Standalone)

Write in Russian by default (or the language of the developer's prose request), keeping code/UI/repo terms as-is. When called inside `brainstorm-task`, omit this standalone template and return the mockup media + variant notes for the brainstorm report instead.

```markdown
### Мокапы: <краткое название>
<1–2 sentences: what was mocked, which runtime ran (Storybook / local stand), and link to the visual artifact + video(s) clearly labeled `[Mockup]`>

### Варианты
- **Вариант A — <название>:** <что видно на скрине/видео, плюсы и компромиссы>
- **Вариант B — <название>:** <что видно на скрине/видео, плюсы и компромиссы>
- **Рекомендация:** <какой вариант лучше и почему>

### Что дальше
Напиши правки для следующей итерации (worktree пока на диске, сервер остановлен) или какой вариант фиксируем в план / отдаём в `/develop-task`.

### Suggestions
<workflow/tooling friction from this run per `../develop-task/references/suggestions.md`, or none>
```
