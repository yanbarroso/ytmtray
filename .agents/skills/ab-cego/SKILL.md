---
name: ab-cego
description: "Test whether an edit to a skill, rule or prompt improves agent results, with a blinded A/B comparison. Use before keeping a non-trivial change to .agents/skills or AGENTS.md."
---

# Blind A/B for skill edits

Adapted from the `eval` playbook in pstack. Skip it for mechanical fixes.

1. **Freeze the plan first.** Write down the two variants, the tasks, the checks and the threshold to keep the edit. Use 3 to 5 real tasks already solved in this repo, each with tests held back from the agent.
2. **Pair the runs.** Run both variants on the same `(task, model)` pairs, at least twice each, in separate worktrees that start before the real solution.
3. **Hide the experiment.** The prompt reads like a normal request. Never mention an eval, a comparison or another version, in the prompt, folder names or branch names.
4. **Check in code first.** The held-back tests and the gate decide. Use a judge only for what they cannot measure, from another vendor, with outputs labelled `x` and `y`. Judge twice with the order swapped; a flipped verdict is a tie.
5. **Check exposure.** Confirm from the thread that the variant run read the new text and that the control run did not.
6. **Decide.** Keep the edit only if it beats the frozen threshold. A gap inside the spread between repeats is inconclusive. Delete a rule that brings no gain.

Report every assigned run, including the ones that failed.
