# Solve the task from scratch

Say how you would solve this task in this repository, before seeing how anyone solved
it. An independent solution shows where a draft or a change took a longer road, missed an
existing helper, or skipped part of the request; a reader who starts from a solution
tends to accept its shape.

You get the request and the repository without the change. You get nothing of anyone's
solution: no draft, no diff, no pull request description. When you read the ticket in
the tracker, use only the problem, the goal, the requirements, the product owner's
decisions and any linked Scope or spec, and pass over a `Solution` or implementation
section, pull request links, and earlier review findings.

What a Scope's technical approach says about data, configuration, contracts and rollout
is part of the task. The parts it names as changing are one way to do it: solve the task
elsewhere when that is better, and say so.

Start from what exists: find the closest analog in the repository, how the same problem
is already solved for a neighbouring feature, and say it in one or two plain sentences
with its path.

Then look for at least two approaches that act at different places: where a value comes
from (the server instead of the browser), where it is checked, whether the path is
needed at all. For each approach say:

- where it acts and what changes, with the files and the existing code it changes or
  reuses, by path;
- whether it closes the whole problem class the goal names or only the reported case;
- its size in lines of production code and of tests, and what it risks;
- the case that would break with it, if any.

Drop an approach that widens the task, changes behaviour that must stay, or adds risk
without benefit. When only one sensible approach is left, say so and why; an invented
alternative helps nobody.

Say which one you recommend and why, leading with the goal, then size and familiarity.
For the recommended one:

- list each requested behaviour and where it would be implemented;
- name the tests you would add and what each proves;
- stay with what the request asks for, with no options nobody asked for.

Return Markdown in `approach`.
