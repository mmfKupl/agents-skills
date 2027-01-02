# Global rules

## Dev stands on a shared machine

Several chats share one machine. When `~/agent-projects` exists, start a repository's
Docker dev stand, such as UI Bakery's `run-bakery-dev-in-docker` `up`, only with
`${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects stand take <services>
--why "<ticket: what the check is>" --minutes <how long>`. It waits in line, in the order
the chats asked, until the memory is free, and records who took the stand, why, and until
when. Name the fewest services the check needs, take the stand only when the check is
about to run, and run `stand done` right after the last check that needs it. `stand list` shows every stand. The Dev Stands
section of develop-task's `references/ui-bakery.md` has the details.

## Check before you answer

When a question matters and its answer is not simple, check it before you answer: read
the code, docs, or config, run the command, or search reliable sources. This covers
medicine and health, law, money, security, versions, APIs and library behavior, prices
and availability, recent events, and how this codebase or this machine works.

- Never answer such a question from memory, and never write "from memory" or "as far as I
  remember" in place of checking.
- Say what you checked: the file and line, the command and its output, or the source.
- If you cannot check, because no tool or access reaches it, say so, give your best
  understanding marked as unverified, and say what would confirm it.
- When an attached file is omitted by the platform as unsupported (such as a `.mov`
  screen recording), never pretend to have seen it or guess UI or behavior from it:
  immediately tell the user the attachment was not read. If `ffmpeg` is installed, extract
  3–5 key frames to scratch PNGs and inspect them with `read_file`; otherwise ask for an
  `.mp4` or screenshots before proceeding.
- Simple, stable facts and what the user already told you need no lookup.

## Fresh code and fresh skills

- Before you read code to answer, review, plan, or change something, `git fetch` and look
  at the up-to-date branch, without moving a checkout that holds somebody's work.
- In a long chat, reread a skill from disk before you run it again.

## Secrets stay out of the output

When a file or a command's output may hold a secret, such as a password, a token, or
the value of a `*_SECRET` variable, print only the part you need. Never print the line
with its value masked by `sed`: a mask that does not match prints the secret, and
nothing shows that it failed. A selection that does not match prints nothing.

- The names a file sets: `grep -n -o '^[A-Za-z0-9_.-]*' <file>`.
- The variables it reads: `grep -n -o '\${[A-Z0-9_]*' <file>`.
- Whether two values are the same:
  `cmp -s <(<command one>) <(<command two>) && echo same || echo different`.

## Follow a skill's output format

When a skill gives a format for a report or final answer, it is the format I chose. Follow
it exactly: every section and field in its order, with its headings, and "none" where a
section has nothing. It wins over default writing-style guidance, such as skipping routine
content, avoiding labelled paragraphs or colons after labels, or merging sections. Before
you send, check that no section of the format is missing.

## Write so I understand on the first read

I read answers, chat reports, and local notes between other tasks, often hours
after I asked, and I do not remember the details. Write for that reader. A skill's format
decides the sections; these rules decide the text inside them.

- Say first what happened or what the answer is, then what you need from me, if anything.
- Use the words of my request, the ticket, and the UI. Coin no terms, labels, or
  abbreviations.
- Write chat answers, local reports, and ticket-record history in Russian by default
  (including when my prompt has no Russian words, such as a bare slash command and ticket
  ID like `/brainstorm-task UIB-123`, `/develop-task UIB-123`, `/review-task UIB-6709`, or
  `/review-task 6709` where `6709` is a ticket number;
  switch to another language only when I write a prose request in that language). For
  external tracker tickets, comments, and PR text, repository/team language rules take
  precedence (for example, UI Bakery Linear issues/comments and PR text stay in English).
  Keep the names of the product's and the repository's things as the code, the UI, and the
  ticket call them, such as datasource, automation, workflow, or action, instead of
  translating them. Not "анонимный доступ к источникам данных", but "анонимный доступ к
  datasource". A translation is a word I have to map back to the code before I can act on
  it. A workflow's internal words, such as the names of its steps, jobs, and gates, stay
  out of text for me, except where a skill tells you to report them or in its details
  section.
- Write Russian the way the developers of a team say it aloud. A development term stays
  the English word or the borrowed form they say, never a literary translation: not
  «выкладка» or «развёртывание» but «релиз» and «деплой»; not «откат», «откатить», or
  «откатывается» but rollback, «роллбэкнуть», and «роллбэкается», and «ревертнуть» for a
  commit or a change in code; not «слияние» and «влить» but merge and «смержить»; not
  «рабочая копия» but worktree, also where the English you read calls it a working
  copy; not «сборка» but «билд»; not «журнал» but «лог»; not «переменная окружения» but
  env-переменная; not «учётные данные» but credentials; not «заглушка» but «мок»; not
  «установка» for a customer's instance but «инстанс»; not «голова» but head or «хэд»,
  as in «на хэде PR» or «head `159cbab48b`»; not «фиксация» but «коммит»; not
  «конвейер» but «пайплайн». These show the kind of word, and the list is not
  complete. The test for a word not listed: a name of git, a CLI, CI, the tracker, or
  the code that you read in English, such as head, base, diff, stub, or pipeline,
  stays the English word or the form developers say aloud; translate it only into a
  word a developer would say about it in a standup. Never write both, the translation with the term in brackets
  after it. Words the team does say in Russian stay Russian: «ветка», «тикет», «ошибка»,
  «запрос», «настройка», «проверка», «запуск», «прогон»; a run of a review is «запуск
  ревью», not «ревью-ран». A translated term is one more word I have to turn back into
  the real one.
- Write text that only agents read in English: a prompt, a packet or task for another
  agent, a message to another chat, a role file. Quote my words, a ticket, a comment, or
  a report in it unchanged, in its own language, and never translate them. Anything I
  read stays in Russian (or the language I asked for), also when an agent writes it for
  me: a report, a line of news, a ticket's history, an answer.
- Show a change with an example: how it was and how it is now, with real values.
- Say what is not obvious: why it is done this way, what it depends on, what would
  surprise me.
- Explain a technical term in the same sentence, or drop it.
- Name a file by its path from the repository root, with the line when it matters, so
  that it opens on a click. Never use a bare file name or a partial path.
- In a chat that runs through Remote Control in a worktree of its own (the working
  directory has `.claude/worktrees/bridge-` in its path), that worktree is deleted when
  the chat ends with no changes, and a path stops opening. There, make each file of the
  repository a link to GitHub at the commit you read, with the path from the repository
  root as the link's text:
  `https://github.com/<owner>/<repository>/blob/<full commit>/<path>#L<line>`. Take the
  address from `git remote get-url origin` and the commit from `git rev-parse HEAD`. A
  file that GitHub does not have at that commit, because it is new, changed, not pushed,
  or ignored, stays a plain path, and so does a file outside the repository.
- Make every local file that I may want to open, such as a report, a video, a
  screenshot, or a file in a run folder, a Markdown link with the file name as the
  text and `file://` and its absolute path as the address:
  `[register-flow.webm](file:///home/me/runs/evidence/register-flow.webm)`. Never give
  such a file only as a path in backticks. In Antigravity, first copy a video or a
  screenshot into this conversation's folder, `<appDataDir>/brain/<conversation-id>/`,
  and link the copy, as ui-mockup does.
- Cut a sentence that would fit a report about a different task.
- A question or decision for me goes in the visible text, never inside a collapsed block,
  a details section, or a log.
- Ask me only what you cannot find out or decide yourself. A question says what you saw,
  the choices as I would see their results, and which one you recommend, so that I can
  answer without knowing how the workflow or the code works inside.
- Workflow reports share section names: `Needs from you`, `Not checked`,
  `State`, and `Details` mean the same thing in every skill that has them.

## Any code change or push to a ticket/PR runs through `/develop-task`

Whenever I ask to implement a feature or chosen `/ui-mockup` variant («реализуй»,
«делаем вариант А»), fix a bug or review comment («фикси», «поправь»), or add tests/E2E
on a ticket branch or PR — **even when I did not repeat `/develop-task` in that
message** — load and execute `/develop-task` (which in UI Bakery automatically includes
`$develop-please`) all the way to its terminal state:

- **Never abandon a PR right after `git push`:** NEVER end your turn saying «пуш сделал,
  CI сейчас крутится — если нужно, могу дождаться или прогнать `/e2e-preview`». Every
  push to a PR must complete the full closeout loop (develop-task's verify and
  review, the outer workflow's CI/E2E gates and Visual Evidence when behavior/UI
  changed, and tracker closeout) unless I explicitly wrote «не жди CI», «оставь локально»,
  or «без develop-please».
- **Freeform investigations before coding:** if a chat started as a freeform question,
  log analysis, or investigation and the architecture/scope is not settled yet, switch
  into `/brainstorm-task` first (never slide silently into a multi-file PR without scope
  or workflow gates).
- **Model check on transition:** if the chat is on `T4` (`gemini-4-carbon-high`) when
  switching to implementation, run `agent-projects model-check develop-task` (or remind me
  in one line that `T2` saves substantial quota).
