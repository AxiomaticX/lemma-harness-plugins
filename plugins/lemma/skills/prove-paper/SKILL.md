---
name: prove-paper
description: Prove a paper's result in Lean 4 with Lemma, have a separate Lemma session review the proof against the paper, and improve it in rounds up to the score the user wants. Use when the user asks to formalize, prove or machine-check a paper's theorem or derivation, or to look for errors in one that way. Not for checking references, or for a quick look at a few equations.
---

# Prove a paper's result with Lemma

One Lemma session writes the proof. Another, which knows nothing of the first, reviews it. You agree the
task with the user, pass work between the two, check what matters, and report.

Follow the `lemma` skill for everything about sessions, runs, files and keeping the user informed.

Lean runs in Lemma. The user does not need it, so never ask them to install it or build anything locally.

## Before you start

- If the user did not name Lemma or this skill, first offer Lemma as the `lemma` skill says, and stop
  there. Go on to step 1 only once they say yes. If they want it done here, do not use this skill.
- When nobody can reply, because you are a subagent or the run is scheduled or headless, do not use this
  skill: it needs the user's answers and a run limit. Do the job here, ask nothing and send nothing.

## 1. Agree on the task

First, before you read the paper or ask anything, check with `list_workflows` that Lemma has both
`prove_paper` and `review_proof`. If either is missing, tell the user that their Lemma does not offer this
yet, and stop.

Get to your questions within a few minutes. Read the paper once, with its appendices. Do not check
formulas, run code or look for errors yet: that is the work the user is about to order. If something
looked wrong as you read, give it one line.

If the paper is public, with an arXiv number, a DOI or a journal reference, do one quick search for an
existing Lean proof of it, using only that reference and its published title. Tell the user if you find
one. If it is a draft, or you cannot tell, do not search: nothing from it, not even its title or a claim,
goes into a search unless the user says yes. Offer the search along with your questions.

Then suggest what to prove: a short list of claims, each with its place in the paper, and what you would
leave out. If the result is numerical or experimental, say so, and suggest a statement that can be proved.

Ask all of these in one message, each with a short explanation, and start nothing before the user has
answered. Keep the message under about 300 words, in plain language: the user may not know Lean, and may
not have the equation numbers in mind. Skip what they have already told you. Give your advice, but never fill in an answer
yourself. If they leave one to you, tell them what you picked.

1. **Goal:** confirm the result, look for errors, or find a stronger result?
2. **Claims:** is the list right? If the paper leaves something open that changes a claim, give the
   options and what each one means.
3. **Score:** which score out of 10 is good enough? The score says how fully and faithfully the proof
   covers the agreed claims.
4. **Rounds:** how many rounds at most? A round is one proof run and one review run. A small claim can
   take an hour per round, a full paper many hours.
5. **Runs:** how many Lemma runs at most, in total? Each one is charged to their Lemma account. The
   rounds need two each; a continuation, a correction or a notebook takes one more. Suggest a number.
6. **Notebook:** should Lemma also make a notebook with the paper and the proof side by side?

### Keep to the run limit

Every `start_workflow`, `send_message` and `answer_questions` is one run, whatever it is for and however
it ends.

Give each proof its own folder, and download everything for it there. Keep the count in `lemma-runs.md` in
that folder: the paper and the agreed claims at the top, then the run limit, runs used, target score,
round, session links, each version's folder and verified score, and what the user decided about a claim.
Update it at every start, after every review and when the user changes a claim, and read it before the
next start, above all in a new conversation. If the file you find is for another paper or task, leave it
alone and start a new folder and file for this one. If you are continuing a task and its file is missing,
ask the user for the limit and how many runs are left. Never attach it to a session. Give the user the
count each time you start a run ("run 3 of 6").

- Before each start, check that it fits the limit. If it does not, stop, say what you have and what the
  next run would do, and ask. Only the user can raise the limit. If they do not, start nothing that does
  not fit, and go to step 6 with what you have, unless they choose a smaller step that fits.
- Every new proof version needs a review. Start a round only if at least two runs are left. Before any run
  in the proof session, answers included and only the notebook excepted, check that one run will be left
  for the review that follows. If not, tell the user, together with any question Lemma asked, and let them
  choose: raise the limit, go ahead without that review, or stop. If they stop, go to step 6 with what you
  have. Finishing a review needs no run kept back.
- If they agreed to rounds but gave no limit, it is two runs per round, plus one for the notebook if they
  want one, with nothing else extra.
- After two runs in a row without an answer, stop and ask, even if runs are left.

## 2. Start the proof

Start the `prove_paper` workflow with `start_workflow`. Attach the paper and give these inputs:

- `claims`: the result, its sections, and the numbered claims, each with its equation or theorem number;
  what is left out; and what the user chose where the paper leaves something open. Give a claim the user
  changed in its new wording, and ask for `SPEC.md` to mark it as different from the paper, with the
  paper's wording beside it.
- `goal`, `target_score` and `rounds`: the user's answers. If they gave more than one goal, use the main
  one and put the others in `notes`.
- `notebook`: always "Not now". You ask for it later, after the last review.
- `notes`: the paper's title, number and version, and "Use only Mathlib, no other Lean library", or the
  libraries the user agreed to. Add: "Add `AxiomCheck.lean`, imported by the default build target. For
  every main theorem it has `#guard_msgs in #print axioms`, with the exact expected axiom message in a doc
  comment directly above, so the build passes now and fails if the axioms change." Also add: "Ask before
  you assume anything without proof. Put an assumption the user agreed to in `approved/`, and nowhere
  else." Also add: "Keep the target score, and any review or its score, out of `SPEC.md` and the project."
  For a draft, or if you cannot tell, also add: "Unpublished. Do not search the web or literature for its
  title, claims or text."

For a draft, or if you cannot tell, tell the user before the first run that Lemma is asked not to search
for it, but that this is not enforced and the review workflow cannot be given the instruction. Start only
if they agree. If they do not, start nothing, and ask how they would like to go on.

Describe the claims by their place in the paper. If you doubt one, tell the user, not Lemma: whether it
finds the problem by itself is a useful test.

If a run ends without an answer, in the proof session or a review session, ask Lemma in the same session
to continue from its files, if the run limit allows it. That is not a new round, but it is a run. If Lemma
asks something, put it to the user.

## 3. Check what comes back

Download the project's zip and `SPEC.md`. Before you pay for a review, read them:

- `SPEC.md` has the agreed claims, as the paper states them. A claim the user changed is there in its new
  wording, marked as different from the paper, with the paper's wording beside it.
- No file contains `sorry`, `admit`, `native_decide` or an added `axiom`, except an assumption in
  `approved/` that the user agreed to. Read every file there, and list each assumption in the report.
- `AxiomCheck.lean` covers every main theorem and is part of the default build. It expects only `propext`,
  `Classical.choice` and `Quot.sound`, plus any assumption the user agreed to.
- The definitions say what the paper says, and the main theorems say what `SPEC.md` says. A counterexample
  must hold for every reasonable reading of the paper.

If Lemma returns a counterexample to an agreed claim and it holds up in your check, tell the user before
you start another run, including the review. Ask whether to have it reviewed as it is, correct the claim,
drop it, or finish. If they want it reviewed as it is, the counterexample is not a mistake, and neither is
a theorem or `SPEC.md` that differs from the claim because of it: do not send those back. Other clear
mistakes still go back first. If they finish, go to step 6; this version has no review.

Send clear mistakes back in the same session first, if the run limit leaves enough for that and the
review. If not, ask the user. A theorem or `SPEC.md` that does not match the current claims is a clear
mistake; one that already matches is not sent back. This is a correction, not a new round.

Download every version, corrected or not, into its own new folder, such as `round-2` or
`round-2-corrected`, since a download never overwrites a file. Check those files, and attach only the zip
and `SPEC.md` from the newest folder to the review.

### When a claim changes

Only the user can correct or drop a claim. When they do, in this step or in step 5, update the claims in
`lemma-runs.md`. Earlier scores no longer count, neither to stop nor as the result, because they are for
the old claims. If no claim is left, there is nothing to review or to show in a notebook: start no more
runs, and go to step 7.

Do not send the change in a message of its own: it goes once, with the correction in this step or with the
review in step 5. In `SPEC.md`, a corrected claim stands next to the paper's wording, and a dropped one
under what is left out. `SPEC.md` says that the user chose this, but not that a review led to it.

### Messages to the proof session

End every message that asks for a new version, whether a continuation, a correction or a round, with the
user's decisions that the session does not know yet, if there are any:

> The user changed the claims. The new list: [claims]. Update `SPEC.md` to match: put a corrected claim
> next to the paper's wording, and a dropped one under what is left out.

> The user keeps claim [x] as it is, although [reason]. Do not change or drop it. Say what you can and
> cannot prove about it.

and then always with:

> Deliver the new version as one zip, with an updated README, and the current `SPEC.md`. List what changed
> in your reply only: keep reviews, their findings and any score out of the zip and `SPEC.md`.

## 4. Have it reviewed

Start the `review_proof` workflow for every version: it opens a **new** session. Attach the paper, the
project's zip and `SPEC.md`. It takes no other input.

Do not send the reviewer your opinion, the target score, an earlier score or an earlier review. Before you
attach the files, look for these in `SPEC.md` and in the whole zip, including the README, comments and any
review file left in it. If you find any, take only that out of a copy, in its own new folder. Build a new
zip from the copy with the same layout, and attach that zip and the cleaned `SPEC.md`. Tell the user what
you took out, and use the new zip for the checksums below.

If the run ends without an answer, or Lemma asks something, do as in step 2, in the review session. Your
message there keeps to the limits above. Until it answers, there is no review and no score.

When it has answered, download the review. Before you use its score, check two things:

1. **The files.** The review lists a sha256 for every source file. Leave out build output, such as
   `.lake/`, and compare the list with the files you sent. Every file in the list must be one you sent,
   with the same checksum, and every `.lean` file you sent must be in the list. Other files you sent, such
   as the README or the Lake settings, may be missing from it: that does not fail the check, but name any
   missing Lake settings or `lean-toolchain` in the report as not confirmed.
2. **The build.** The review gives the exit code of `lake build`, and it is 0. Matching checksums do not
   show that the build worked.

If either fails or is not in the review, the review is **unverified**. Tell the user what did not match.
Do not use its score, to stop or to start another round, and never report it as the result. Ask whether to
review again, which is one more run. If the files match and the build failed, the build error is itself a
finding: offer to send that to the proof session instead, as a correction, then repeat steps 3 and 4. If
the user wants neither, go to step 6.

Check each serious finding, and each error it reports in the paper, against the paper
and the Lean before you repeat it. If you and the reviewer disagree and the files do not settle it,
tell the user both views.

## 5. Decide what comes next

Only a verified review counts here. For an unverified one, follow step 4.

First settle any agreed claim that the review says is false. Check its reason against the paper and the
Lean. If it is clearly wrong, tell the user why, and keep the claim. If it holds up, or you cannot settle
it, tell the user what you found and ask whether to correct the claim, drop it, keep it as it is, or
finish. Start nothing before they answer. If they keep it, do not ask again for the same reason.

Then take the first of these that applies, and only that one:

1. **The user chose to finish.** Start no more proof or review runs. Go to step 6.
2. **The user corrected or dropped a claim just now, after this review.** Start a round, whatever the
   score. If no round or fewer than two runs are left, ask the user first. If no claim is left, go to step
   7.
3. **The score reaches the target.** Stop, and go to step 6. Do not start a round for small text
   corrections: list them in your report.
4. **No round or fewer than two runs are left, or the last round brought no progress.** Stop, tell the
   user what is missing, and ask whether to go on, with a higher limit if needed. If yes, start a round;
   if no, go to step 6. A low score that is right is a good result.
5. **Anything else.** Start a round.

To start a round, send the review to the **proof** session as a file. Rename it first, for example
`review-round-2.md`, since Lemma refuses a file name the session already has. Send it with this, then end
it as in "Messages to the proof session":

> An independent review scored the project [score] out of 10; the target is [target]. This is round
> [n] of at most [number]. The full review is attached. Follow the playbook's instructions for findings
> from a review. The findings, most serious first: [list]. If you disagree with a point on the
> evidence, say so and why.

Then repeat steps 3 and 4, and come back here.

Keep every version. The **version to report** is the one with the highest verified score for the current
claims, even if a later one scored lower or is unverified. If there is none, it is the newest version, and
it has no score.

## 6. Notebook

Only if the user wanted one, only if there is a version to show, only once no more proof or review runs
will follow, and only within the run limit. Ask for it in the proof session, following its own
instructions for the notebook, and pass on the restrictions and errors you confirmed. Name the version to
report from step 5, and attach its zip under a new name, such as `final-version.zip`, so that the notebook
does not use a later version.

The user opens it in Lemma, where the Lean files are, so give them the link to the session and offer to
open it. A downloaded copy may not run without those files. Download it only to check that the quoted
theorems match the files of that version and that it claims no more than was proved. If you did not see it
running, say so in the report.

## 7. Report

Short, for someone who does not know Lean:

1. What was proved, in the version to report from step 5, its score, and that a separate Lemma session
   gave it. If it has no verified review for the current claims, say so and give no score. Mention any
   later version that scored lower or is unverified, and why. Add how many runs were used, out of the
   limit.
2. What was not proved, every restriction, and every claim the user corrected or dropped, with the paper's
   wording.
3. What is wrong or unclear in the paper: errors, gaps and conventions apart, and whether they affect the
   main result.
4. What you checked, what only Lemma checked, and what nobody checked.
5. Where the files are, which folder holds that version, and the links to the sessions.
