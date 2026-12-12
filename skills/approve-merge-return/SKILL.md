---
name: approve-merge-return
description: "Accept a reviewed change: approve the ticket's pull request, merge it with a squash, and give the ticket back to whoever did the work in the team's done status. Use only when the user writes `$approve-merge-return` (or `/approve-merge-return` in Claude Code and Antigravity)."
---

# Approve, Merge, and Return

One command for the end of a review that accepts the work: the pull request is
approved and merged, and the ticket goes back to the person who did the work, as done.
`$post-findings-return` is the other end, for work that goes back with findings.

The command is the developer's permission for these three steps, on this one ticket
and its one pull request. It permits nothing else: no comment, no push, no change to
the branch, no other ticket.

## What it acts on

Take the ticket and the pull request in this order and say which you took:

1. the ticket or the pull request the developer names;
2. the ticket of the last review in this chat;
3. in a project chat, the ticket the developer names:
   `agent-projects board <project> <ticket>` shows its pull request and its last
   review.

The pull request is the one the ticket links, or the one the review read. When the
ticket has several open pull requests, or none, ask which one and change nothing.

## 1. Check before anything changes

Read the pull request's state now
(`gh pr view <n> --json state,isDraft,mergeable,mergeStateStatus,reviewDecision,headRefOid,baseRefName,author,statusCheckRollup`).
Stop, change nothing, and say what you saw when:

- the pull request is closed, merged already, or a draft;
- it has conflicts with its base;
- a required check failed or is still running. Do not wait for it, and do not turn on
  auto-merge: say which check, and that the command can be run again when it is green;
- its author is the developer's own GitHub account **and** the ticket is NOT in
  `In AI Review`: GitHub lets nobody approve their own pull request, and there is nobody
  else to return the ticket to (when the ticket IS in `In AI Review`, an agent opened the
  PR under the developer's account for their review — proceed, skipping step 2 approval
  and moving `In AI Review` → `Done` while keeping the same assignee).

Ask once, and go on only after a yes, when:

- the head is not the commit the last review read, so code that nobody reviewed would
  be merged: name both commits and how many commits came since;
- the last review on record gave a verdict other than ready, or left findings that no
  later review or comment closes: name them in one line each;
- there is no review of this pull request on record at all.

A yes to one of these covers that one question, not the next.

## 2. Approve

`gh pr review <n> --approve`, with no text unless the developer gave some. When an
approval of this account on this head is already there, do not add a second. When the PR
is self-authored on an `In AI Review` ticket, skip `gh pr review --approve` (GitHub
rejects self-approval) and proceed directly to step 3 if repository branch protection
allows merging without an external approval (otherwise stop and report that another
reviewer's approval is required).

## 3. Merge with a squash

`gh pr merge <n> --squash --match-head-commit <the head you checked>`. The flag makes
GitHub refuse when a commit arrived after the check; then stop and say so.

- Leave the squash commit's title and text as GitHub makes them, unless the
  repository's notes say how to write them.
- Never pass `--admin`, and never `--auto`: a merge that the rules refuse is a reason
  to stop and say what the rules want, such as a second approval.
- Do not delete the branch yourself; the repository's own setting decides that.
- When the merge fails after the approval went through, stop: do not touch the ticket,
  and say that the pull request is approved and not merged, with GitHub's words.

Read the pull request back and check that it is merged, and take the merge commit.

## 4. Return the ticket as done

1. **Who did the work**, the first that is known:
   - the person the developer names;
   - when the ticket is in `In AI Review`, its current assignee (or the developer when
     unassigned): keep the same assignee and move to `Done`;
   - the author of the merged pull request, found in the tracker by the name or the
     email of that GitHub account;
   - the person the ticket was assigned to before the developer, when the tracker
     shows the ticket's history.
   When none of them is known, ask whom to give it to; the merge stays, and the
   ticket stays as it is until the answer.
2. **What changes:** the ticket's assignee becomes that person, and its status becomes
   the one where the team keeps finished work: the status the repository's notes name
   for a merged change, else `Done`, else the team's completed status with that
   meaning. When the tracker moved the ticket by itself on the merge, to that status
   or to a later one, leave the status and set only the assignee. Change nothing
   else: not the labels, the priority, or the title.
3. **Read it back** and check that the assignee and the status are the ones set.

With no ticket, as for a bare pull request, approve and merge, and say that there is
no ticket to return.

## Output

In the developer's language, one line for what was done, with links, and what was not
done and why; then the Suggestions line. For example:

```markdown
**Merged** [#7692](https://github.com/uibakery/uibakery/pull/7692) into `dev` as `1a2b3c4d5e` (approved, squash). [UIB-6381](https://linear.app/uibakery/issue/UIB-6381) → Adam Korzun, Done (was you, In Review).
Suggestions: none.
```

When it stopped before the merge, the first line says what stopped it and what is
true now, such as "Not merged: the check `e2e` is still running. Nothing was changed."

The Suggestions line follows
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md).
