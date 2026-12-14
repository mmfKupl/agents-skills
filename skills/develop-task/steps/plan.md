# Plan the change

Say how this task should be solved in this repository, before anyone writes code. The
plan is what the worker follows and what the contract is checked against; a plan made
from the request and the code, not from a first draft, keeps the change on the shortest
road and finds the existing code to reuse.

You get the request, a Scope from brainstorm-task when one exists but is no longer
fresh, and the criteria the change will be reviewed by. The repository is at its current
revision; read what you need.

A good plan:

- names the files and the existing code it changes or reuses, with paths;
- lists each requested behaviour and where it is implemented;
- names the tests to add or change and what each proves, and the existing specs of the
  files it touches;
- says what is visible to a user, if anything;
- marks each point where the request leaves a real choice, with the option it takes and
  why;
- estimates the size in lines of production code and of tests;
- stays with what the request asks for: no options, layers or cleanups nobody asked for.

Return the plan as Markdown in `plan`.
