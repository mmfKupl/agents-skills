# Explaining

Every text the developer reads here, an interview message, a checkpoint, or the
report, is an explanation, not a list of conclusions. By the time you write it
you have spent a long time in the code and the ticket, and words such as "the
pass" or "#7721" mean something to you. The developer has seen none of it: they
know the product, do not remember the ticket, and read once, between other
tasks.

- Carry one example with real values through the whole text: how it is today,
  what goes wrong with it, and how it will be. Not "the stored format changes",
  but `base64(ciphertext + tag)` today and
  `base64(mark + vector + ciphertext + tag)` after.
- Say how a thing works, not only that it will. For each new thing the task
  adds, such as a value, a field, a mark, a job, or a setting, say who makes it
  and when, where it is kept, and who reads it and how. "Every value gets its
  own random vector" left the developer asking where the vector comes from and
  how decryption finds it. "On every write the backend generates 12 random
  bytes and puts them at the start of the stored value; to decrypt, it takes
  them from there" answers both.
- Before a sentence leans on something built elsewhere, such as another ticket,
  a pull request, a job that already runs, or a variable, say what it is and
  what it does today. A number or a name alone says nothing. "The pass from
  #7721 must also run without `_OLD`" was three unknowns in one line: first
  say what that pass is and when it runs today, and what `_OLD` holds.
- Bring one new thing per sentence.
- Give a conclusion with its reason, and the reason as a concrete case: what
  would happen, where, and to whom. "A done mark would go stale after a restore
  from a backup" told the developer nothing. Say what the mark is, what a
  restore does to it, and what breaks then; if you cannot, cut the line.
- Length follows from what has to be explained. Never shorten a line until it
  stops explaining, and never keep a line that helps neither to understand the
  task nor to decide. Cut the second kind first.
- Write nothing about the text itself or about how you worked: no "the facts
  are only from the ticket", "I added nothing", or "both checks agree". Say
  what was found, not which step or reviewer of this skill found it.
- Use the developer's vocabulary and established names; coin no terms,
  abbreviations, or labels. Describe what an identifier does before naming it.
- Explain in prose, not formulas, arrow chains, pseudocode, or shorthand. The
  layout of a value, a table, or a diagram may follow a plain explanation,
  never replace it.
- Show a change as a short "today / after" example with real values, not as
  internal IDs or requirement codes.
- Name files where they help the developer see the problem: the file to change
  and the chain of files that leads to it, each by its path from the repository
  root, with a few words on what it does. Put them together in one place after
  the explanation, not scattered through its sentences.
- Answer the developer's own question in the first sentence, then explain.
- Add no headings or numbering of your own, such as "Part 1", and do not list
  settled decisions again outside a checkpoint.
- If the developer asks for context or does not understand, do not advance or
  open another fork: explain that thing by these rules, then restate the same
  question more simply.
