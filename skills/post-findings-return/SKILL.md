---
name: post-findings-return
description: "Post a review's findings to the ticket, as post-findings does, and then return the ticket to whoever did the work: assign it to them and move it to the team's in-progress status. Use only when the user writes `$post-findings-return` (or `/post-findings-return` in Claude Code and Antigravity)."
---

# Post Findings and Return

One command for the end of a review that sends the work back: the findings go to the
ticket, and the ticket goes to the person who did the work, with the findings on it.
`$post-findings` alone posts and changes nothing else; this command is the
developer's permission for both steps, on this one ticket.
`$approve-merge-return` is the other end, for work that is accepted.

## 1. Post

Do everything [`../post-findings/SKILL.md`](../post-findings/SKILL.md) says, with the
same report, place, and comment, and with what the developer asked to add or leave
out. Read that file first.

- When posting fails, stop: return nothing, and say so.
- When the review found nothing and so nothing is posted, ask before returning.
- With no ticket, as for a review of a bare pull request, post as post-findings says
  and say that there is no ticket to return. Do not request changes on the pull
  request instead.

## 2. Return the ticket

1. **Who did the work**, the first that is known:
   - the person the developer names;
   - when the ticket is in `In AI Review` (an agent did the work under the developer's
     account and waits for their review), its current assignee (or the developer when
     unassigned): return it straight from `In AI Review` to `In Progress` on that same
     assignee without asking;
   - the author of the reviewed pull request, found in the tracker by the name or the
     email of that GitHub account;
   - the person the ticket was assigned to before the developer, when the tracker
     shows the ticket's history.
   When none of them is known, or when the ticket is not in `In AI Review` and the one
   found (without being explicitly named by the developer) is the developer themselves,
   ask whom to give it to and change nothing.
2. **What changes:** the ticket's assignee becomes that person (staying the same
   assignee when returning from `In AI Review`), and its status becomes
   the one where the team keeps work in progress: the status the repository's notes
   name for it, else `In Progress`, else the team's started status with that meaning.
   Change nothing else: not the labels, the priority, the title, or the pull request.
   Exception for UI Bakery `In AI Review` returns: if the Linear description still starts
   with a stale `🤖 Agent status: ✅ ...` line from `$develop-please`, update that status
   line to `🤖 Agent status: ⚠️ returned from review (findings posted)` (keeping the rest
   of the description untouched) so the issue does not advertise a green ready state while
   back in `In Progress`.
   For UI Bakery, the project-master notes say what "return the ticket to its author"
   means there: assign it to the author (or keep the same assignee when returning from
   `In AI Review`) and move it to `In Progress`
   ([`../project-master/references/ui-bakery.md`](../project-master/references/ui-bakery.md)).
3. **Read it back** and check that the assignee and the status are the ones set.

## Output

The two lines of post-findings' Output, with the return added to the first: to whom
and to which status the ticket went, and from whom it came; when it was not returned,
why. For example:

```markdown
**Posted** to [UIB-6381](https://linear.app/uibakery/issue/UIB-6381#comment-…): P1 — 1, simpler — 7. Returned to Adam Korzun, In Progress (was you, In Review).
Suggestions: none.
```

The Suggestions line follows
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
and covers both skills.
