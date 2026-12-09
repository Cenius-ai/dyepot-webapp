# Installing DyePot

DyePot is a single Python file plus a thin packaging wrapper. There is nothing to
configure, nothing to migrate and no server to start.

## Prerequisites

| Need | Why | Notes |
| --- | --- | --- |
| Python 3.9 or newer | runs `dyepot.py` | `python3 --version`. 3.9, 3.10, 3.11 and 3.12 all work. |
| Nothing else | the tool is standard library only | no database, no system packages, no network |

You do **not** need root, `sudo`, `apt-get`, Docker, a virtualenv or an internet
connection to use the tool. `install.sh` only uses pip.

## Step 1 - install (installs, then exits)

```bash
bash install.sh
```

That runs, in order: `pip install --upgrade pip setuptools wheel`,
`pip install -r requirements.txt` (the test runner), `pip install -e .`
(which puts the `dyepot` console command on your PATH), and a self check that
imports the module and prints the version. It exits without starting anything.

Skip this step entirely if you only want to run `python3 dyepot.py ...` from the
checkout - the file has no dependencies.

## Step 2 - create and seed the journal

```bash
python3 dyepot.py mordants
```

The journal is created and seeded with the five standard mordants the first time any
command runs. There is no separate seed command: the store seeds itself on the normal
boot path, and the seed never duplicates rows on later runs.

Where it lives:

- `$DYEPOT_HOME/dyepot.json` if `DYEPOT_HOME` is set
- otherwise `~/.dyepot/dyepot.json`

The directory is created `0700` and the file `0600`. Every write is a temp file in
the same directory plus `os.replace`.

## Step 3 - run it

```bash
python3 dyepot.py mordants
python3 dyepot.py mordants calc --mordant alum --fiber 100
python3 dyepot.py dyebaths add --dye "madder root" --fiber 100 --exhaustion 62
python3 dyepot.py harvests species add Madder --latin "Rubia tinctorum"
python3 dyepot.py harvests add --species madder --part root --grams 250
```

After step 1 the shorter form works too:

```bash
dyepot mordants
```

Guided, non-interactive tour of everything:

```bash
bash demo.sh
```

## Step 4 - tests

```bash
python3 -m pytest
```

52 end-to-end tests, no network, no fixtures on disk; each test builds its own
journal in a temp directory.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `is not valid JSON - restore a backup or delete it to start fresh` (exit 4) | the journal was truncated or hand-edited badly. Restore a copy, or delete it to start clean. DyePot never overwrites a file it cannot parse. |
| `Wrong passphrase.` three times (exit 3) | a passphrase is set and did not match. Nothing was read or written. |
| `No mordant chrome. Known codes: ...` (exit 2) | the code you typed is not in the table; run `python3 dyepot.py mordants` to see the codes. |
| Journal in the wrong place | set `DYEPOT_HOME=/path/to/dir` before running. |
| `dyepot: command not found` | step 1 was skipped; either run `python3 dyepot.py ...` from the checkout or run `bash install.sh`. |

## Uninstalling

```bash
pip3 uninstall dyepot   # removes the console command
rm -rf ~/.dyepot        # removes the journal (or keep it as a backup)
```
