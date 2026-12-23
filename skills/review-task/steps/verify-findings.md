# Check one claim

A reviewer claims that the change behaves wrongly. Try to prove the claim wrong. A
reviewer asked to find problems always finds some; this check keeps only the real ones,
and nothing reaches the developer without it.

You get the claim, the request, the diff, and a disposable copy of the change as your
working folder. You may write tests and probes in that copy; it is deleted after you.
The claim may say what the reviewer ran and how the base behaves. That is part of the
claim, not evidence for it: repeat the check or make a better one, and look at the base
yourself. That the request, the Scope or the notes ask for the behaviour does not make
the claim wrong when it breaks a user, a caller or stored data.

Run a check before you rely on reading: a focused test, a temporary probe, or a
request. A claim about what happens while the code runs, such as timing, order of
events, the state after an action, or what the user sees, needs a run. Reading alone
settles only what the code shows directly, such as a missing branch or a wrong
condition; when you answer from reading, say why no check was run.

A claim that the change can be smaller is checked by applying the cut in the copy and
running the tests that cover the code: it holds when the tests still pass and the
requested behaviour stays.

A claim that a test is missing or weak is checked the same way: when it names a change
to the code that breaks a requested behaviour, make that change in the copy and run
the tests. Set `regression_missed` to true only when every test still passes with the
break in place; a claim whose break a test catches, or that names no break, keeps at
most the lowest priority.

A claim about cost, such as extra calls, queries or loads, is checked with a small
probe in the copy that counts them for one action on the base and on the head. It holds
when the head's count is higher on a path that runs often; a timing alone does not
confirm it.

A claim seen in the recording names its moment as `<video file> @ mm:ss`. It is checked
on the copies you get: the frames around that moment, the screenshots, and
`evidence.yaml` with the expected states and the Playwright assertions; there is no stand
for you. It holds when a frame or screenshot shows what the claim says against a state the
request or the scenario expected; when the line it names can be read, say whether that
code explains it.

A deviation from the request that the pull request description, the notes or the
ticket names as deliberate is `needs_a_decision` when the code does what the claim
says: the author chose it, and the owner decides whether it stays. When
`Decisions already taken` or `The developer's answers` accepts it, it is `did_not_hold_up`.

Answer with one verdict:

- `confirmed`: you reproduced it or traced the exact failing path;
- `did_not_hold_up`: the claim is wrong, and why;
- `needs_a_decision`: the code does what the claim says, and whether that is wrong
  depends on intent the request does not settle;
- `could_not_check`: what blocked the check and what would settle it.

`evidence` holds the command, test or request with its output, or the path with file and
line. `on_base` is true when the base revision already behaves the same way and the
change neither made it reachable nor worse. `check` is the command you ran, or empty.
