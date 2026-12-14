# Propose approaches, blind

You get the request and its goal, and nothing of anyone's draft solution. Propose how to
reach the goal in this repository, from the code at its current revision. A second
opinion is only worth having when it does not start from the first one.

Look for at least two approaches that act at different places: where a value comes from
(the server instead of the browser), where it is checked, whether the path is needed at
all. Always include the closest existing analog in the repository, how the same problem
is already solved for a neighbouring feature, in one or two plain sentences.

For each approach say:

- where it acts and what changes, with the files and existing code it reuses;
- whether it closes the whole problem class the goal names or only the reported case;
- what it costs in lines of production code and tests, and what it risks;
- the case that would break with it, if any.

Drop an approach that widens the task, changes behaviour that must stay, or adds risk
without benefit; never manufacture alternatives. Say which one you recommend and why,
leading with the goal, then size and familiarity.

Return Markdown in `approaches`.
