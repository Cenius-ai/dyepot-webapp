# Using DyePot

Walkthroughs of what the tool actually does. Every command below is real and can be
pasted into a shell; `--help` on anything prints examples and the exit codes.

- [A mordant bath, start to finish](#a-mordant-bath-start-to-finish)
- [Editing the table](#editing-the-table)
- [Logging and finding a dyebath](#logging-and-finding-a-dyebath)
- [The harvest shelf](#the-harvest-shelf)
- [Locking the journal](#locking-the-journal)

## A mordant bath, start to finish

You have 250 g of wool dry and want a standard alum mordant, then an iron saddening
pass on the same fibre.

```bash
$ python3 dyepot.py mordants calc --mordant alum --fiber 250
fibre weight  250.0 g
%WOF used     4.0 % (alum, standard)
source range  2.0 - 8.0 %WOF (ALUM, default 4.0)
grams         10.00 g alum

250.0 g fiber x 4.0 % WOF (alum, standard) = 10.00 g alum

$ python3 dyepot.py mordants calc --mordant iron --fiber 250 --strength heavy
250.0 g fiber x 4.0 % WOF (iron, heavy) = 10.00 g iron
```

`--strength light` gives the low end of the row, `standard` the default and `heavy`
the high end. If a recipe gives you a percentage directly, use `--pct`:

```bash
$ python3 dyepot.py mordants calc --mordant tannin --fiber 250 --pct 8
250.0 g fiber x 8.0 % WOF (tannin, --pct override) = 20.00 g tannin
```

The source range is still printed, so you can see whether the borrowed ratio sits
inside or outside the range the table holds.

## Editing the table

The five seeded rows are ordinary rows: edit them, and `reset` brings back the
shipped values.

```bash
$ python3 dyepot.py mordants edit ALUM --wof 1:6
Updated ALUM: 2.0-8.0 -> 1.0-6.0 %WOF

$ python3 dyepot.py mordants add --code MYRO --name Myrobalan --wof 5:15 --default 10 --note "Tannin-rich; good on cotton"
Added MYRO Myrobalan 5.0-15.0 %WOF (default 10.0).

$ python3 dyepot.py mordants reset
Restored 5 seeded mordants (ALUM, IRON, COPPER, TIN, TANNIN); 1 custom row kept.
```

Editing a range changes the calculator immediately, because the row is the only
source of truth. Seeded rows cannot be deleted:

```bash
$ python3 dyepot.py mordants delete ALUM
ALUM is seeded - edit it or run `dyepot mordants reset`
[exit 2]
```

Validation is per field and always exits 2 without writing: `%WOF low must be <= high`,
`%WOF high must be 100 or less`, `code must be 2-8 letters A-Z`.

## Logging and finding a dyebath

```bash
$ python3 dyepot.py dyebaths add --dye "madder root" --mordant ALUM --fiber 100 \
    --dyestuff 50 --exhaustion 62 --temp 90 --minutes 60 --notes "River water"
Logged dyebath #1 - madder root, ALUM, 62 % exhausted

$ python3 dyepot.py dyebaths
ID  DATE        DYE           MORDANT  FIBER g  EXHAUSTION
--  ----------  ------------  -------  -------  ----------
 1  2025-09-14  madder root   ALUM      100.00      62.0 %

Showing 1 of 1 dyebaths
```

`--date` defaults to today. `--mordant` is optional; without it the table shows a
dash rather than refusing the entry. Exhaustion is your own reading, 0-100.

Filter by dye text and an inclusive date window:

```bash
$ python3 dyepot.py dyebaths --dye madder --since 2025-01-01 --until 2025-12-31
...
Showing 2 of 9 dyebaths (dye~madder, 2025-01-01..2025-12-31)
```

With no match you get a different message, and the total, so you can tell "nothing
logged" from "nothing matched":

```bash
$ python3 dyepot.py dyebaths --dye woad
No dyebaths match dye~woad - 9 dyebaths logged in total. Drop the filter to see all of them.
```

Change one field without touching the rest, then delete without renumbering:

```bash
$ python3 dyepot.py dyebaths edit 3 --exhaustion 71
Updated dyebath #3: exhaustion_pct 62.0 -> 71.0

$ python3 dyepot.py dyebaths delete 3
Delete dyebath #3 (madder root, 62.0 % exhausted) [y/N] y
Deleted dyebath #3 - remaining ids are unchanged (1, 2, 4).
```

`delete` asks first; `--yes` skips the prompt for scripts. When stdin is not a
terminal and `--yes` was not given, the delete is refused instead of hanging.

## The harvest shelf

Species first, then what came off the plant:

```bash
$ python3 dyepot.py harvests species add Madder --latin "Rubia tinctorum"
Added species madder - Madder (Rubia tinctorum).

$ python3 dyepot.py harvests add --species madder --part root --grams 250 \
    --date 2025-09-14 --plot "bed 3"
Logged harvest #1 - Madder, root, 250.00 g on 2025-09-14

Madder now 250 g on hand across 1 harvest.

$ python3 dyepot.py harvests
SPECIES  LATIN             ON HAND  HARVESTS  LAST
-------  ----------------  -------  --------  ----------
Madder   Rubia tinctorum  250.00 g         1  2025-09-14
```

`harvests show madder` prints the species header and its ledger, newest first:

```bash
$ python3 dyepot.py harvests show madder
Madder (Rubia tinctorum) - 640 g on hand across 3 harvests

ID  DATE        PART   GRAMS  PLOT   NOTES
--  ----------  ----  ------  -----  --------------
 1  2025-09-14  root  250.00  bed 3  Two-year roots
 ...
```

Editing or deleting a harvest recomputes the totals. Deleting a species that still
holds stock is refused:

```bash
$ python3 dyepot.py harvests species delete madder
Cannot delete madder: 3 harvests still reference it
[exit 2]
```

`--part` accepts `root`, `leaf`, `flower`, `bark`, `stem`, `whole`; anything else is
rejected with that list. Grams must be greater than 0.

## Locking the journal

```bash
$ python3 dyepot.py auth set
New passphrase:
Repeat passphrase:
Passphrase set. It is asked once before any command that reads the journal.

$ python3 dyepot.py mordants
Passphrase:
CODE    NAME    LOW %WOF  DEFAULT  HIGH %WOF  NOTE
...

$ python3 dyepot.py mordants        # three wrong attempts
Passphrase: Wrong passphrase.
Passphrase: Wrong passphrase.
Passphrase: Wrong passphrase.
[exit 3]
```

`auth status` never needs the passphrase, `auth change` and `auth clear` ask for the
current one first, and scripts can pipe it in:

```bash
printf '%s\n' "$PASSPHRASE" | python3 dyepot.py dyebaths
```
