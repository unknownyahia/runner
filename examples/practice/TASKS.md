# Run: practice
use: claude codex

## T1 Ten parts of a notes app
who: claude
makes: LIST.md
makes: parts.tsv (id, part, why)

List ten parts that a small app for notes must have, each with a reason in one sentence. The ids are P01 to P10.
Write parts.tsv first, then LIST.md from it: one line for each part.

## T2 The same parts, blind
who: codex
makes: LIST.md
makes: parts.tsv (id, part, why)

List ten parts that a small app for notes must have, each with a reason in one sentence. The ids are P01 to P10.
Write parts.tsv first, then LIST.md from it: one line for each part.

## T3 Join both lists
who: claude
reads: T1
reads: T2
makes: joined.tsv (id, part, from)

Make one list of the two tables in/T1/parts.tsv and in/T2/parts.tsv. Two entries are the same part if they give a
person the same ability, also in other words. If you are not sure, keep both. In the column from write T1, T2 or both.

## T4 A table of colors
who: codex
makes: colors.tsv (id, color, use)

This task shows how the runner looks at results. For this one task, this card allows an exception from standing rule 3.
Step 1, as long as NOW.md names no missing column: write colors.tsv with the columns id and color alone and three rows,
write "done" as the first line of out/STATE.md, and end the session.
Step 2, when NOW.md names the missing column: add it, with a short use for each color, and write "done" again.

## T5 A question for you
who: claude
model: sonnet high
makes: ANSWER.md

First ask which color the user likes most: write "blocked: which color do you like most?" as the first line of
out/STATE.md, and end the session. When NOW.md gives the user's words, write the color and one sentence about it in
ANSWER.md, then "done".

MORE
