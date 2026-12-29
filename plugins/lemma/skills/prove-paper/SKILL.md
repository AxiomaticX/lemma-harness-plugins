---
name: prove-paper
description: Prove a paper's result in Lean 4 with Lemma, have a separate Lemma session review the proof against the paper, and improve it in rounds up to the score the user wants. Use when the user asks to formalize, prove or machine-check a paper's theorem or derivation, or to look for errors in one that way. Not for checking references, or for a quick look at a few equations.
---

# Prove a paper's result with Lemma

One Lemma session writes the proof. Another, which knows nothing of the first, reviews it. You agree the
task with the user, pass work between the two, check what matters, and report.

Follow the `lemma` skill for everything about sessions, runs, files and keeping the user informed.

Lean runs in Lemma. The user does not need it, so never ask them to install it or build anything locally.

## 1. Agree on the task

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
it ends. Keep the count, and give it to the user each time you start one ("run 3 of 6").

- Before each start, check that it fits the limit. If it does not, stop, say what you have and what the
  next run would do, and ask. Only the user can raise the limit.
- If they agreed to rounds but gave no limit, it is two runs per round, with nothing extra.
- After two runs in a row without an answer, stop and ask, even if runs are left.

## 2. Start the proof

Start the `prove_paper` workflow with `start_workflow`. Attach the paper and give these inputs:

- `claims`: the result, its sections, and the numbered claims, each with its equation or theorem number;
  what is left out; and what the user chose where the paper leaves something open.
- `goal`, `target_score` and `rounds`: the user's answers. If they gave more than one goal, use the main
  one and put the others in `notes`.
- `notebook`: always "Not now". You ask for it later, after the last review.
- `notes`: the paper's title, number and version, and "Use only Mathlib, no other Lean library", or the
  libraries the user agreed to.

First check with `list_workflows` that Lemma has both `prove_paper` and `review_proof`. If either is
missing, tell the user that their Lemma does not offer this yet, and stop.

Describe the claims by their place in the paper. If you doubt one, tell the user, not Lemma: whether it
finds the problem by itself is a useful test.

If a run ends without an answer, ask Lemma in the same session to continue from its files, if the run
limit allows it. That is not a new round, but it is a run. If Lemma asks something, put it to the user.

## 3. Check what comes back

Download the project's zip and `SPEC.md`. Before you pay for a review, read them:

- `SPEC.md` has the agreed claims, as the paper states them, and the user's score.
- No file outside `approved/` contains `sorry`, `native_decide` or an added `axiom`.
- The definitions and main theorems say what the paper says. A counterexample must hold for every
  reasonable reading of the paper.

Send clear mistakes back in the same session first, if the run limit leaves enough for that and the
review. If not, ask the user. Then download the zip and `SPEC.md` into a new
folder, since a download never overwrites a file, and check them. Use these files for the review.

## 4. Have it reviewed

Start the `review_proof` workflow for every version: it opens a **new** session. Attach the paper, the
project's zip and `SPEC.md`. It takes no other input.

Do not send the reviewer your opinion, an earlier score or an earlier review.

When it ends, download the review. Before you use its score, check two things:

1. **The files.** The review lists a sha256 for every source file. Compute them for the project you sent,
   leaving out build output, and compare both lists. Every file must be in both, with the same checksum.
2. **The build.** The review gives the exit code of `lake build`, and it is 0. Matching checksums do not
   show that the build worked.

If either fails or is not in the review, the review is **unverified**. Tell the user what did not match.
Do not use its score, to stop or to start another round, and never report it as the result. Ask whether
to review again, which is one more run. If the files match and the build failed, the build error is
itself a finding: offer to send that to the proof session instead.

Check each serious finding, and each error it reports in the paper, against the paper
and the Lean before you repeat it. If you and the reviewer disagree and the files do not settle it,
tell the user both views.

## 5. Next round

If a verified review scores below the target, and rounds and runs are left, send the review to the
**proof** session as a file, with:

> An independent review scored the project [score] out of 10; the target is [target]. This is round
> [n] of at most [number]. The full review is attached. Follow the playbook's instructions for findings
> from a review. The findings, most serious first: [list]. If you disagree with a point on the
> evidence, say so and why. Deliver the new version as one zip, with an updated README, and list what
> changed.

Then repeat steps 3 and 4. Stop at the target, or when the rounds or runs are used up. If a round brings no
progress, stop early and say why. Below the target, tell the user what is missing and ask whether to go
on. A low score that is right is a good result.

At the target, do not start a round for small text corrections. List them in your report.

## 6. Notebook

Only if the user wanted one, only after the last review, and only within the run limit. Ask for it in the
proof session, following its own instructions for the notebook, and pass on the restrictions and errors
you confirmed.

The user opens it in Lemma, where the Lean files are, so give them the link to the session and offer to
open it. A downloaded copy may not run without those files. Download it only to check that the quoted
theorems match the files and that it claims no more than was proved. If you did not see it running, say
so in the report.

## 7. Report

Short, for someone who does not know Lean:

1. What was proved, the score, and that a separate Lemma session gave it. If the last review was
   unverified, say so instead of giving a score. Add how many runs were used, out of the limit.
2. What was not proved, and every restriction.
3. What is wrong or unclear in the paper: errors, gaps and conventions apart, and whether they affect the
   main result.
4. What you checked, what only Lemma checked, and what nobody checked.
5. Where the files are, and the links to the sessions.
