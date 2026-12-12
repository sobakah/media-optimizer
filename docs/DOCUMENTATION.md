# Writing and reworking documentation

Rules for the documents of a software project. They name no project, so they can be used in any. Read them before you change a document, and follow the procedure at the end when you rework one.

## What goes where

Each document has one reader and one job. Each fact has one home; other documents link to it.

| Document | Reader | Holds |
|---|---|---|
| `README.md` | people using the program | what it does, installing, using, limits |
| Design document | people changing the code | how it works, and why it's that way |
| `CLAUDE.md` | Claude sessions | commands, rules, traps |
| `CHANGELOG.md` | people updating | what changed, by version |
| Comments in the code | people reading that code | details of that place |
| Git history | people asking "since when, and why?" | dates, measurements, who decided |

## Content

- **Describe what the program does now.** When something changes, change the sentence that describes it. Don't add a section "as built" or "update" below the old text.
- **Keep plans apart.** An idea that isn't built stands in a list of ideas, never among the features.
- **Take finished things out:** done tasks, answered questions, passed phases, logs of tests.
- **Give a reason only if it keeps someone from undoing a decision** or from repeating a failed attempt. One sentence is usually enough.
- **Leave out what the code says better:** names of columns and functions, exact sizes and timings. Name a number only if the reader needs it to decide something.
- **Leave out dates, who asked, and measurements.** They belong in the commit message. Exceptions: a fact that will expire ("until March 2027"), or a limit of someone else's service that was found by measuring.
- **Nothing personal** in a public repository: names, home paths, contents of someone's files, details of a machine.

## Form

- The most important thing comes first, in the document and in each section.
- One idea per bullet, at most about 40 words. Longer means it's two bullets, or too much detail.
- Short, complete sentences in everyday words. Explain a technical term or leave it out.
- Steps are numbered lists, comparisons are tables, explanations are sentences.
- Names of buttons and settings are written exactly as in the program.
- Aim for these lengths: README 1,200 words, design document 5,000, `CLAUDE.md` 4,500. When a document outgrows its length, shorten something before you add.

## Checking against the program

Don't trust the old text, not even where it's detailed. Check each claim at its source:

| Claim | Source |
|---|---|
| a feature exists | the code that does it, not its plan |
| a setting and its default | the settings schema |
| the name of a button, menu or page | the texts in the interface's source |
| a number | the constant in the code |
| requirements, versions, file formats | build files, manifests, lists in the code |
| a command | run it, or say that you didn't |
| a path, link or section | open it |

If you can't confirm a claim, remove it or say that it's unconfirmed.

## Reworking a document

1. Read all the documents first, and note facts that stand in several places and claims that contradict each other.
2. List what refers to the document: code comments, build files, other documents. Section numbers that are cited stay as they are, or the citations change in the same commit.
3. Decide for each section: keep, shorten, move to its home, or remove.
4. Write it anew from the facts. Cutting words out of old sentences keeps their structure, and that's often the problem.
5. Check every claim as above. Also check the sentences you just wrote: a summary easily says more than its source did.
6. Compare with the old version. Rules, decisions and traps must still be somewhere.
7. Commit it with the words before and after, and what was found to be wrong.

## Mistakes to look for

These were found when the rules were written:

- Planned features described as if they existed.
- "As built" sections that contradict the text above them.
- The same fact in four places, not all up to date.
- Single bullets of 300 words.
- Finished tasks that stayed in the list of open ones.
- References to sections and instructions that didn't exist.

## Before you commit

- [ ] Every feature named exists, and no plan is described as a feature.
- [ ] Commands, paths, links and cited sections work.
- [ ] Names match the interface.
- [ ] No fact is told in two documents.
- [ ] No dates, no "now" or "new", no personal data.
- [ ] A new reader finds the first thing they need on the first screen.
