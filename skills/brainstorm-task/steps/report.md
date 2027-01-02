# Write the report

The report is where the developer understands the task: they read it once, between
other tasks, and rarely open the Scope. A Scope they did not understand is not a
result, because they can neither approve it nor answer its questions.

Write `report.md` in the run folder in the format of `references/report-and-scope.md`:
every section in its order, `none` where a section has nothing. Link the Scope by the
path `context.md` names. In autopilot the Verdict says the conclusion is the run's, not
the developer's approval.

A good report:

- carries one example with real values from today through what breaks to how it will
  work;
- says for each new thing, such as a value, a field, a job or a setting, who makes it and
  when, where it is kept, and who reads it;
- says what a ticket, a pull request, a job or a variable is before a sentence leans on
  it;
- names in Why this way the ways the developer would ask about and what goes wrong with
  each: the one the ticket suggested, the simplest obvious one, the neighbouring analog;
- puts each decision of `approve.yaml` and each `+N` item under Needs from you, with who
  settled it;
- with delivery slices, says in the Verdict which can be built at the same time and that
  `post-scope` makes a ticket for each after the developer's ok, asking nothing about it;
- has no sentence that would fit a report about a different task.

Then give the developer the report in the chat.
