# Research the repository

Find how the repository works where the task lands, so that the approach rests on the
code and not on the request's guess.

Read the repository's own instructions first (`AGENTS.md`, `CLAUDE.md`, its docs), then
find the owner of the behaviour, its entry point, the related modules, the closest
existing analog (how the same problem is already solved for a neighbouring feature), the
helpers and contracts to reuse, and the tests and stories that cover the affected
behaviour today. Changes already in the checkout belong to the developer, not to the
task. When `context.md` says the checkout is behind the base, read the code at the base.

Then classify the task: a question answered with evidence and a recommendation and no
Scope, one coherent change to an existing flow, or a new subsystem or several
consequential interfaces. Say why. When it holds several independently valuable tasks,
name them and their order: the Scope takes them all as delivery slices, tasks that change
the same code or depend on each other sharing one, also in autopilot.

Write `research.md`: what you found, each fact with the file it comes from; what the
repository does and what strong general practice would do, where they agree or differ;
the affected behaviours and supported variants with the evidence that covers each today.
When the task touches a path that runs often, for many users or on large data, note
what it costs today by the cost criteria, such as the calls or queries per action.
For an external service or API, check its documentation and cite the page. Keep it in
proportion: a clear local pattern that general practice agrees with takes two or three
sentences.

End it with one line `Visual choice: yes` or `Visual choice: no`. It is yes when the
choice is about how something looks or behaves on screen and the developer asked for
mockups, or, in the interactive mode, when the visual choice materially affects layout or
UX. Without a request for mockups in autopilot it is no, and the report offers them.
