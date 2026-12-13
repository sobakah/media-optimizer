# Writing commits

Rules for the commits of a software project. They name no project, so they can be used in any. They follow what GNOME, GTK, Git and the Linux kernel ask of their contributors (links at the end).

The reader is someone who doesn't know the project and has found a line with `git blame`. The commit should tell them what changed and why, without the rest of that day's work.

## One change per commit

- **A commit makes one change that can be explained, reviewed and reverted by itself.** If the subject needs "and", a semicolon or a list, it's usually several commits.
- **Every commit builds and passes the tests**, so that `git bisect` works.
- **What belongs to a change goes with it:** its test, its translations, its line in the changelog, the sentence in the README that it makes wrong.
- **Everything else is a commit of its own**, however small: a typo, a formatting run, a dependency, a packaging or CI change, a reworked document, a note for later.
- **Prepare first, then change.** Moving or renaming code is one commit that changes no behaviour; the new behaviour is the next one.
- **Large features come in steps that each work:** the database, the logic with its tests, the interface, the settings. Size alone is no reason to split: one change can be long.
- **Findings of a review are fixed one by one**, each with its test. "Fix review findings" says nothing to someone who didn't read the review. Trivial ones of the same kind may share a commit.

## The message

```
Keep playlist covers when the cache is cleared

Covers chosen by hand were stored in the cache folder, so clearing the
cache deleted the only copy. They now live in the data folder, and the
existing ones are moved there at the next start.

Tested: a new test clears the cache and finds the cover again. Not
tried: a data folder on another drive.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
```

- **Subject:** what the commit does, in the imperative ("Add", "Fix", "Keep"), starting with a capital, without a full stop. Aim for 50 characters, at most 72. It should make sense in a list of subjects.
- **Area prefix:** optional, where the subject doesn't say which part it means: `Flatpak: Allow access to the music folder`. Use the same few names each time. No types such as `feat:` or `fix:`, as the verb already says it.
- **Body:** what was wrong or missing, why this solution, and what it doesn't cover. The diff shows how. Wrapped at 72 characters. Only an obvious change goes without one.
- **Length:** most bodies need 30 to 80 words, and over 150 is too many. The first sentence gives the problem or the result, so a reader can stop there.
- **The result, not the way there.** A message written while working through a problem tells the story of it: what was tried, what turned up, which case came next. Write it anew from the finished diff. Keep a failed attempt only if someone would try it again, in one sentence. What the program does in detail belongs in its documents.
- **Tested:** what was run and what wasn't, in a sentence or two.
- **References:** an earlier commit as `1a2b3c4 (Subject, 2026-01-31)`, so it can still be found if the hash changes. A fix for a certain commit ends with `Fixes: 1a2b3c4 ("Subject")`, an issue with `Closes #12`.
- **AI is named.** A commit written by or with an AI ends with a trailer naming the model, such as `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. It's never left out: readers should know how the code was made. (GTK asks for the opposite; this is a deliberate difference.)
- **Nothing personal** in a public repository: names, home paths, contents of someone's files.

## Tidy up before pushing

Work in progress may be untidy; what is pushed isn't. A mistake in a commit that isn't pushed yet is folded into it instead of being fixed in a new one:

```sh
git commit --fixup=1a2b3c4              # the correction, for the commit it belongs to
git rebase --autosquash origin/main     # folds each correction into its commit
git rebase --exec 'make test' origin/main   # tests each commit by itself
```

Then read `git log --stat origin/main..` as a stranger would. Squash corrections and false starts, not separate changes that happen to be about the same feature.

## After pushing

**Pushed commits and tags stay as they are.** Others may have them, releases are built from them, and other repositories may name their hashes. A mistake is corrected with a new commit, a faulty release with a new version. The exception is a secret or personal data: revoke the secret first, as rewriting doesn't take it back.

## Releases

A release is a commit of its own with only the version, the changelog's heading and the packaging's entries. Fixes go in before it.

Only this commit has the project's own version in its subject. Other commits say what they change, not which release they came after or belong to: not "Fixes from a review of the changes since 0.2.1". The tags and the changelog tell the release.

## Before you push

- [ ] Each commit can be described in one sentence without "and".
- [ ] No commit corrects another one that isn't pushed either.
- [ ] Each commit builds and passes the tests.
- [ ] The bodies say why, and what wasn't tested, in at most 150 words.
- [ ] The AI's trailer is there.
- [ ] No personal data in messages or changes.

## Where the rules come from

- [GNOME Handbook: commit messages](https://handbook.gnome.org/development/commit-messages.html): one sentence, imperative, at most 72 characters, optional prefix, the body says why.
- [GTK: CONTRIBUTING.md](https://github.com/GNOME/gtk/blob/main/CONTRIBUTING.md): the message is "an email sent to the developers (or yourself, six months down the line)".
- [Linux kernel: submitting patches](https://docs.kernel.org/process/submitting-patches.html): one problem per patch, each one builds and runs, `Fixes:`.
- [Git: SubmittingPatches](https://git-scm.com/docs/SubmittingPatches): separate commits for separate changes, 50 characters as a soft limit, how to cite a commit.
- [git-tag: on re-tagging](https://git-scm.com/docs/git-tag#_on_re_tagging): why a pushed tag isn't moved.
- [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) was considered and left out: its types serve tools that write changelogs and version numbers, and here both are written by hand.
