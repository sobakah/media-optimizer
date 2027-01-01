# A root cause to decide on

A work order for a Claude session in this repository. A review on 2027-01-01 looked for commits that work around a problem instead of fixing its cause. Delete this file in the commit that settles it.

**This was found by reading commit messages and some of the code.** Nothing was reproduced, and no tests were run. It is a question of design for the owner, so bring a plan first and build afterwards.

## Which result belongs to which original is guessed

- **Cause:** nothing that a later run reads says which file was made from which. The name and the modification time decide, as a result takes its original's time.
- **Worked around in:**
  - 5a01478: `verify --fix` deleted the only copy, as it took an unrelated video of the same name for the original. The time now decides.
  - cf86312: queued originals are deleted only while a result with their name and time is there.
  - 4f538a6: two pictures exported with one name at one moment are compared by content (`_shares_time`). Its message names what is left: after a run in place has removed one of the two, a later run can't tell any more and leaves the other.
- **Why it matters:** this program deletes originals, so a wrong guess can cost a file.

**To weigh with the owner:**

| Way | For | Against |
|---|---|---|
| Keep a record of source, result, size and time | answers the question directly | another file that can be lost, or be wrong after files are moved |
| Read it from the file journal, which has `converted` entries | the data exists already | check first: whether it is always written, reaches back far enough and names what is needed |
| Leave it | no new state; the known cases are handled | the gap above stays |

Whatever is chosen, a missing or outdated record must never lead to a deletion: then the checks of today decide.

**Done when** the case left open by 4f538a6 has a test and passes, or the owner has decided to leave it and `CLAUDE.md` says so in one sentence.
