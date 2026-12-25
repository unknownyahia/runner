# Run: night
use: claude codex

## T1 What the app must do
who: claude
reads: ideas.md
makes: NEEDS.md
makes: needs.tsv (id, need, why)

ideas.md holds loose ideas for a small app that keeps notes. Turn them into the list of what the app must do.
One row for each need, with a reason in one sentence. Leave out what is only nice to have, and say so in NEEDS.md.
A good row: N04 | find a note by any word in it | people remember a word, not a title

## T2 Check of T1
who: codex
reads: ideas.md
reads: T1
makes: findings.tsv (id, where, problem, fix) or empty

Find what T1 forgot, doubled or misread. Each finding names the row or the line that it is about.

## T3 Fix what the check found
who: claude
reads: T1
reads: T2
makes: NEEDS.md
makes: needs.tsv (id, need, why)

Answer every finding of T2: repair it, or say in NEEDS.md why not. If there is none, copy both files unchanged.

## T4 Ways to store the notes
who: claude
reads: ideas.md
makes: WAYS.md
makes: ways.tsv (way, good, bad, fits)

Compare three ways to store the notes: plain files, one database file, a server. Try each one on paper with 10,000
notes and two devices. End with the one that you advise, and with what would change your mind.

## T5 How other apps sync
who: claude
web: yes
reads: public/apps.md
makes: SYNC.md

public/apps.md names five apps. Read their public pages on syncing, and say in half a page for each what they do when
two devices changed the same note. Give the address of every page that you used.

## T6 What people asked for
who: codex
reads: feedback/
makes: wishes.tsv (id, wish, count, quote)

Read every file in feedback/. Group the same wishes, count them, and give one short quote for each.

## T7 A plan for the tests
who: codex
reads: T6
makes: tests.tsv (id, wish, test)

One test for each wish that at least three people have: what a person does, and what must then be on the screen.

## T8 The plan on one page
who: claude
model: opus max
reads: T3
reads: T4
reads: T5
makes: PLAN.md

One page for the team: what we build first, how we store the notes, and the three largest risks.

## T9 The last look
who: codex
model: sol max
reads: T3
reads: T7
reads: T8
makes: verdict.tsv (point, right, why)

Does PLAN.md follow from T3 and T7? One row for each claim of the plan.

END
