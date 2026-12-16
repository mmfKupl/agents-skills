# Close the holes and decide

A reader on the other vendor tried to write develop-task's contract from the Scope
alone. `guesses.yaml` lists what it had to guess; each guess is a hole in the Scope.
When there is no `guesses.yaml`, the run had no challenge and only the decisions below
remain.

For each guess, close the hole in `scope.md`: add the missing requirement, limit, text
or check, or say in the Scope why it is left to the builder. Then audit the Scope
against every message of the developer and the ticket, not against summaries: the
latest explicit correction wins, and exact decisions such as numbers, texts, file names,
permissions and error behaviour stay exact.

Write `approve.yaml`:

```yaml
holes:                 # every guess id from guesses.yaml
  G1: "<how the Scope closes it now, or why it stays with the builder>"
decisions:             # what the run decided for the developer
  - {decision: "...", why: "...", settled_by: <the developer | the code | the blind approach | autopilot default>}
questions:             # what only the developer can decide
  - {question: "...", answer: "..."}
```

Quote every text value: a `: ` or ` #` inside an unquoted one breaks the YAML.

In autopilot, decide every open product choice with the smallest independently useful
default, mark it under Assumptions in the Scope, list it in `decisions`, and put it to
the developer as a numbered question in the report; leave `answer` empty. In the
interactive mode, ask the developer each question with the question template from
`references/interactive.md`, one decision per message, and write their answer; the run
stops for the developer while a question has no answer.
