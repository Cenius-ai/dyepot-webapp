"""End-to-end tests for DyePot.

Every test drives the real command line in a throwaway $DYEPOT_HOME, so the
tests exercise argparse, validation, the atomic store and the exit codes the
README documents - not internal helpers.
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "dyepot.py"


@pytest.fixture()
def home(tmp_path):
    target = tmp_path / "journal"
    target.mkdir()
    return target


def run(args, home, stdin="", expect=0):
    env = dict(os.environ)
    env["DYEPOT_HOME"] = str(home)
    env.pop("NO_COLOR", None)
    env.pop("TERM", None)
    proc = subprocess.run(
        [sys.executable, str(CLI)] + list(args),
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
    )
    if expect is not None:
        assert proc.returncode == expect, (
            "exit %s for %r\nstdout:\n%s\nstderr:\n%s"
            % (proc.returncode, args, proc.stdout, proc.stderr)
        )
    return proc


def journal(home):
    return json.loads((home / "dyepot.json").read_text())


# --------------------------------------------------------------------------
# First run, journal file and the mordant reference
# --------------------------------------------------------------------------


def test_first_run_seeds_five_mordants_with_tight_permissions(home):
    out = run(["mordants"], home).stdout
    for code in ("ALUM", "IRON", "COPPER", "TIN", "TANNIN"):
        assert code in out
    data = journal(home)
    assert data["schema_version"] == 1
    assert [row["code"] for row in data["mordants"]] == [
        "ALUM",
        "IRON",
        "COPPER",
        "TIN",
        "TANNIN",
    ]
    assert all(row["seeded"] for row in data["mordants"])
    assert data["profile"]["display_name"] == "dyer"
    assert stat.S_IMODE(os.stat(home / "dyepot.json").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(home).st_mode) == 0o700
    assert [p.name for p in home.iterdir()] == ["dyepot.json"]


def test_seeds_are_not_duplicated_on_second_run(home):
    run(["mordants"], home)
    run(["mordants"], home)
    assert len(journal(home)["mordants"]) == 5


def test_help_lists_the_four_command_groups(home):
    out = run(["--help"], home).stdout
    for group in ("mordants", "dyebaths", "harvests", "auth"):
        assert group in out
    assert "exit codes" in out
    assert "0  success" in out and "2  " in out and "3  " in out and "4  " in out


def test_help_block_ends_with_examples_and_exit_codes(home):
    out = run(["mordants", "calc", "--help"], home).stdout
    assert "examples:" in out
    assert "dyepot mordants calc --mordant alum --fiber 100" in out
    assert out.rstrip().endswith(
        "4  the journal file is unreadable, corrupt or a newer schema"
    )


def test_notes_wrap_inside_the_requested_width(home):
    out = run(["mordants", "--width", "60"], home).stdout
    assert max(len(line) for line in out.splitlines()) <= 60
    out = run(["mordants", "--width", "80"], home).stdout
    assert max(len(line) for line in out.splitlines()) <= 80


def test_plain_output_has_no_ansi_escapes(home):
    out = run(["--plain", "mordants"], home).stdout
    assert "\x1b" not in out


def test_mistyped_subcommand_names_the_valid_ones_and_exits_2(home):
    proc = run(["mordants", "bogus"], home, expect=2)
    assert "invalid choice" in proc.stderr
    for name in ("show", "calc", "add", "edit", "delete", "reset"):
        assert name in proc.stderr


# --------------------------------------------------------------------------
# F1: lookup and the percent-WOF calculator
# --------------------------------------------------------------------------


def test_calc_standard_strength_uses_the_default(home):
    out = run(["mordants", "calc", "--mordant", "alum", "--fiber", "100"], home).stdout
    assert "100.0 g fiber x 4.0 % WOF (alum, standard) = 4.00 g alum" in out
    assert "2.0 - 8.0 %WOF" in out


def test_calc_heavy_uses_the_top_of_the_range(home):
    out = run(
        ["mordants", "calc", "--mordant", "iron", "--fiber", "250", "--strength", "heavy"],
        home,
    ).stdout
    assert "250.0 g fiber x 4.0 % WOF (iron, heavy) = 10.00 g iron" in out


def test_calc_light_uses_the_bottom_of_the_range(home):
    out = run(
        ["mordants", "calc", "--mordant", "tin", "--fiber", "200", "--strength", "light"],
        home,
    ).stdout
    assert "1.00 g tin" in out


def test_calc_pct_override_still_shows_the_source_range(home):
    out = run(
        ["mordants", "calc", "--mordant", "tannin", "--fiber", "250", "--pct", "8"], home
    ).stdout
    assert "250.0 g fiber x 8.0 % WOF (tannin, --pct override) = 20.00 g tannin" in out
    assert "5.0 - 20.0 %WOF" in out


def test_calc_unknown_mordant_lists_known_codes(home):
    proc = run(["mordants", "calc", "--mordant", "chrome", "--fiber", "100"], home, expect=2)
    assert "No mordant chrome. Known codes: ALUM, IRON, COPPER, TIN, TANNIN" in proc.stderr


def test_calc_rejects_out_of_range_fibre_weight(home):
    proc = run(["mordants", "calc", "--mordant", "alum", "--fiber", "0"], home, expect=2)
    assert "fiber weight must be between 0.1 and 50000 g" in proc.stderr
    assert journal(home)["dyebaths"] == []


def test_calc_rejects_out_of_range_pct(home):
    proc = run(
        ["mordants", "calc", "--mordant", "alum", "--fiber", "100", "--pct", "140"],
        home,
        expect=2,
    )
    assert "pct must be between 0 and 100" in proc.stderr


def test_mordants_show_prints_range_default_and_note(home):
    out = run(["mordants", "show", "tin"], home).stdout
    assert "0.5 - 2.0 %WOF" in out
    assert "1.0 %WOF (standard strength)" in out
    assert "Stannous chloride" in out


# --------------------------------------------------------------------------
# F2: the editable table
# --------------------------------------------------------------------------


def test_mordants_add_persists_custom_row(home):
    out = run(
        [
            "mordants",
            "add",
            "--code",
            "MYRO",
            "--name",
            "Myrobalan",
            "--wof",
            "5:15",
            "--default",
            "10",
        ],
        home,
    ).stdout
    assert "Added MYRO Myrobalan 5.0-15.0 %WOF (default 10.0)." in out
    codes = [row["code"] for row in journal(home)["mordants"]]
    assert "MYRO" in codes
    assert "MYRO" in run(["mordants"], home).stdout


def test_mordants_edit_prints_before_after_and_persists(home):
    out = run(["mordants", "edit", "ALUM", "--wof", "1:6"], home).stdout
    assert "Updated ALUM: 2.0-8.0 -> 1.0-6.0 %WOF" in out
    alum = next(row for row in journal(home)["mordants"] if row["code"] == "ALUM")
    assert (alum["wof_low"], alum["wof_high"]) == (1.0, 6.0)
    assert "1.0 - 6.0 %WOF" in run(["mordants", "show", "ALUM"], home).stdout


def test_mordants_delete_refuses_seeded_rows(home):
    proc = run(["mordants", "delete", "ALUM", "--yes"], home, expect=2)
    assert "ALUM is seeded - edit it or run `dyepot mordants reset`" in proc.stderr
    assert len(journal(home)["mordants"]) == 5


def test_mordants_delete_custom_row(home):
    run(["mordants", "add", "--code", "MYRO", "--name", "Myrobalan", "--wof", "5:15"], home)
    out = run(["mordants", "delete", "MYRO", "--yes"], home).stdout
    assert "Deleted MYRO (Myrobalan)." in out
    assert "MYRO" not in [row["code"] for row in journal(home)["mordants"]]


def test_mordants_reset_restores_seeds_and_keeps_custom_rows(home):
    run(["mordants", "edit", "ALUM", "--wof", "1:6"], home)
    run(["mordants", "add", "--code", "MYRO", "--name", "Myrobalan", "--wof", "5:15"], home)
    out = run(["mordants", "reset"], home).stdout
    assert "Restored 5 seeded mordants" in out
    assert "1 custom row kept" in out
    data = journal(home)
    alum = next(row for row in data["mordants"] if row["code"] == "ALUM")
    assert (alum["wof_low"], alum["wof_high"]) == (2.0, 8.0)
    assert "MYRO" in [row["code"] for row in data["mordants"]]


def test_mordants_add_rejects_a_reversed_range(home):
    proc = run(
        ["mordants", "add", "--code", "TEST", "--name", "Test", "--wof", "9:3"],
        home,
        expect=2,
    )
    assert "%WOF low must be <= high" in proc.stderr
    assert "TEST" not in [row["code"] for row in journal(home)["mordants"]]


def test_mordants_add_rejects_duplicate_and_bad_codes(home):
    run(["mordants", "add", "--code", "MYRO", "--name", "Myrobalan", "--wof", "5:15"], home)
    proc = run(["mordants", "add", "--code", "MYRO", "--name", "Again", "--wof", "1:2"], home, expect=2)
    assert "Mordant MYRO already exists" in proc.stderr
    proc = run(["mordants", "add", "--code", "X1", "--name", "Bad", "--wof", "1:2"], home, expect=2)
    assert "code must be 2-8 letters A-Z" in proc.stderr


# --------------------------------------------------------------------------
# F3: the dyebath exhaustion log
# --------------------------------------------------------------------------


def test_dyebath_add_reports_the_logged_entry(home):
    out = run(
        [
            "dyebaths",
            "add",
            "--dye",
            "madder root",
            "--mordant",
            "ALUM",
            "--fiber",
            "100",
            "--dyestuff",
            "50",
            "--exhaustion",
            "62",
        ],
        home,
    ).stdout
    assert "Logged dyebath #1 - madder root, ALUM, 62 % exhausted" in out
    entry = journal(home)["dyebaths"][0]
    assert entry["id"] == 1
    assert entry["date"]
    assert entry["exhaustion_pct"] == 62.0


def test_dyebath_without_mordant_shows_a_dash(home):
    out = run(["dyebaths", "add", "--dye", "walnut", "--fiber", "200", "--exhaustion", "40"], home).stdout
    assert "Logged dyebath #1 - walnut, -, 40 % exhausted" in out
    listing = run(["dyebaths"], home).stdout
    assert "walnut" in listing


def test_dyebaths_list_newest_first_with_counts(home):
    run(["dyebaths", "add", "--dye", "madder", "--fiber", "100", "--exhaustion", "62", "--date", "2024-04-01"], home)
    run(["dyebaths", "add", "--dye", "walnut", "--fiber", "200", "--exhaustion", "40", "--date", "2025-04-01"], home)
    run(["dyebaths", "add", "--dye", "indigo", "--fiber", "150", "--exhaustion", "81", "--date", "2023-04-01"], home)
    lines = [line for line in run(["dyebaths"], home).stdout.splitlines() if line.strip()]
    assert "Showing 3 of 3 dyebaths" in "\n".join(lines)
    assert lines.index(next(l for l in lines if "walnut" in l)) < lines.index(
        next(l for l in lines if "madder" in l)
    )


def test_dyebaths_filter_reports_showing_x_of_y(home):
    for dye, when in (
        ("madder root", "2024-05-01"),
        ("madder root", "2024-06-01"),
        ("walnut", "2025-05-01"),
    ):
        run(["dyebaths", "add", "--dye", dye, "--fiber", "100", "--exhaustion", "50",
             "--date", when], home)
    out = run(
        ["dyebaths", "--dye", "madder", "--since", "2024-01-01", "--until", "2024-12-31"],
        home,
    ).stdout
    assert "Showing 2 of 3 dyebaths (dye~madder, 2024-01-01..2024-12-31)" in out
    assert "walnut" not in out


def test_dyebaths_filter_with_no_match_says_so(home):
    run(["dyebaths", "add", "--dye", "walnut", "--fiber", "100", "--exhaustion", "50"], home)
    out = run(["dyebaths", "--dye", "madder"], home).stdout
    assert "No dyebaths match dye~madder" in out
    assert "Drop the filter" in out


def test_dyebath_validation_rejects_bad_exhaustion(home):
    proc = run(
        ["dyebaths", "add", "--dye", "indigo", "--fiber", "100", "--exhaustion", "140"],
        home,
        expect=2,
    )
    assert "exhaustion must be between 0 and 100" in proc.stderr
    assert journal(home)["dyebaths"] == []


def test_dyebath_show_reports_missing_id(home):
    run(["dyebaths", "add", "--dye", "madder", "--fiber", "100", "--exhaustion", "62"], home)
    proc = run(["dyebaths", "show", "7"], home, expect=2)
    assert "No dyebath #7. Latest ids: 1-1." in proc.stderr


def test_dyebath_edit_changes_only_the_named_field(home):
    run(
        ["dyebaths", "add", "--dye", "madder", "--mordant", "ALUM", "--fiber", "100",
         "--exhaustion", "62", "--date", "2025-01-02"],
        home,
    )
    run(["dyebaths", "edit", "1", "--exhaustion", "71"], home)
    entry = journal(home)["dyebaths"][0]
    assert entry["exhaustion_pct"] == 71.0
    assert entry["dye_material"] == "madder"
    assert entry["mordant_code"] == "ALUM"
    assert entry["fiber_weight_g"] == 100.0
    assert entry["date"] == "2025-01-02"


def test_dyebath_delete_keeps_remaining_ids(home):
    for dye in ("madder", "walnut", "indigo"):
        run(["dyebaths", "add", "--dye", dye, "--fiber", "100", "--exhaustion", "50"], home)
    out = run(["dyebaths", "delete", "2", "--yes"], home).stdout
    assert "Deleted dyebath #2" in out
    assert [entry["id"] for entry in journal(home)["dyebaths"]] == [1, 3]
    run(["dyebaths", "add", "--dye", "cochineal", "--fiber", "100", "--exhaustion", "50"], home)
    assert journal(home)["dyebaths"][-1]["id"] == 4


def test_delete_without_yes_refuses_when_not_interactive(home):
    run(["dyebaths", "add", "--dye", "madder", "--fiber", "100", "--exhaustion", "50"], home)
    proc = run(["dyebaths", "delete", "1"], home, expect=2)
    assert "--yes" in proc.stderr
    assert len(journal(home)["dyebaths"]) == 1


# --------------------------------------------------------------------------
# F4: the harvest inventory
# --------------------------------------------------------------------------


def test_species_add_then_harvests_roll_up_totals(home):
    run(["harvests", "species", "add", "Madder", "--latin", "Rubia tinctorum"], home)
    listing = run(["harvests"], home).stdout
    assert "Madder" in listing and "0.00 g" in listing

    run(["harvests", "add", "--species", "madder", "--part", "root", "--grams", "250",
         "--date", "2025-09-14", "--plot", "bed 3"], home)
    run(["harvests", "add", "--species", "madder", "--part", "root", "--grams", "260",
         "--date", "2025-08-02"], home)
    run(["harvests", "add", "--species", "madder", "--part", "leaf", "--grams", "130",
         "--date", "2025-06-20"], home)

    out = run(["harvests", "show", "madder"], home).stdout
    assert "Madder (Rubia tinctorum) - 640 g on hand across 3 harvests" in out
    assert "bed 3" in out
    assert "2025-09-14" in out


def test_harvests_detail_is_newest_first(home):
    run(["harvests", "species", "add", "Woad"], home)
    run(["harvests", "add", "--species", "woad", "--part", "leaf", "--grams", "10",
         "--date", "2024-07-01"], home)
    run(["harvests", "add", "--species", "woad", "--part", "leaf", "--grams", "20",
         "--date", "2025-07-01"], home)
    out = run(["harvests", "show", "woad"], home).stdout
    assert out.index("2025-07-01") < out.index("2024-07-01")


def test_harvest_validation_rejects_zero_grams_and_bad_parts(home):
    run(["harvests", "species", "add", "Madder"], home)
    proc = run(["harvests", "add", "--species", "madder", "--part", "root", "--grams", "0"],
               home, expect=2)
    assert "grams must be greater than 0" in proc.stderr
    proc = run(["harvests", "add", "--species", "madder", "--part", "seed", "--grams", "10"],
               home, expect=2)
    assert "part must be one of root, leaf, flower, bark, stem, whole" in proc.stderr
    assert journal(home)["harvests"] == []


def test_unknown_species_lists_the_known_ones(home):
    run(["harvests", "species", "add", "Madder"], home)
    run(["harvests", "species", "add", "Woad"], home)
    proc = run(["harvests", "add", "--species", "nettle", "--part", "leaf", "--grams", "10"],
               home, expect=2)
    assert "No species nettle. Known: madder, woad" in proc.stderr


def test_species_delete_is_blocked_while_harvests_exist(home):
    run(["harvests", "species", "add", "Madder"], home)
    for grams in ("250", "200", "190"):
        run(["harvests", "add", "--species", "madder", "--part", "root", "--grams", grams], home)
    proc = run(["harvests", "species", "delete", "madder", "--yes"], home, expect=2)
    assert "Cannot delete madder: 3 harvests still reference it" in proc.stderr


def test_harvest_edit_recomputes_the_species_total(home):
    run(["harvests", "species", "add", "Madder", "--latin", "Rubia tinctorum"], home)
    run(["harvests", "add", "--species", "madder", "--part", "root", "--grams", "250"], home)
    run(["harvests", "add", "--species", "madder", "--part", "root", "--grams", "200"], home)
    run(["harvests", "add", "--species", "madder", "--part", "leaf", "--grams", "190"], home)
    out = run(["harvests", "edit", "1", "--grams", "200"], home).stdout
    assert "640 g on hand" not in out
    assert "590 g on hand across 3 harvests" in out
    assert "590 g on hand across 3 harvests" in run(["harvests", "show", "madder"], home).stdout


def test_harvest_delete_drops_total_and_count(home):
    run(["harvests", "species", "add", "Madder"], home)
    run(["harvests", "add", "--species", "madder", "--part", "root", "--grams", "250"], home)
    out = run(["harvests", "delete", "1", "--yes"], home).stdout
    assert "0 g on hand across 0 harvests" in out
    assert journal(home)["harvests"] == []


def test_empty_species_can_be_deleted(home):
    run(["harvests", "species", "add", "Woad"], home)
    out = run(["harvests", "species", "delete", "woad", "--yes"], home).stdout
    assert "Deleted species woad" in out
    assert journal(home)["species"] == []


# --------------------------------------------------------------------------
# F5: profile and the optional passphrase
# --------------------------------------------------------------------------


def test_auth_status_shows_display_name_and_state(home):
    out = run(["auth", "status"], home).stdout
    assert "dyer - passphrase: not set - " in out


def test_passphrase_gates_reads_and_accepts_the_right_one(home):
    run(["auth", "set", "--passphrase", "indigo-2025"], home)
    assert "passphrase: set" in run(["auth", "status"], home).stdout
    out = run(["mordants"], home, stdin="indigo-2025\n").stdout
    assert "TANNIN" in out


def test_three_wrong_passphrases_exit_3_and_touch_nothing(home):
    run(["auth", "set", "--passphrase", "indigo-2025"], home)
    before = (home / "dyepot.json").read_text()
    proc = run(["mordants"], home, stdin="a\nb\nc\n", expect=3)
    assert proc.stderr.count("Wrong passphrase.") == 3
    assert "TANNIN" not in proc.stdout
    assert (home / "dyepot.json").read_text() == before


def test_auth_clear_removes_the_gate(home):
    run(["auth", "set", "--passphrase", "indigo-2025"], home)
    run(["auth", "clear", "--yes"], home, stdin="indigo-2025\n")
    assert "passphrase: not set" in run(["auth", "status"], home).stdout
    assert "TANNIN" in run(["mordants"], home).stdout


def test_auth_change_requires_the_current_passphrase(home):
    run(["auth", "set", "--passphrase", "indigo-2025"], home)
    proc = run(["auth", "change", "--passphrase", "new-plan"], home, stdin="wrong\nwrong\nwrong\n", expect=3)
    assert proc.stderr.count("Wrong passphrase.") == 3
    run(["auth", "change", "--passphrase", "new-plan"], home, stdin="indigo-2025\n")
    assert "TANNIN" in run(["mordants"], home, stdin="new-plan\n").stdout


# --------------------------------------------------------------------------
# Empty states, corruption and the write contract
# --------------------------------------------------------------------------


def test_empty_dyebaths_names_the_next_command(home):
    proc = run(["dyebaths"], home)
    assert "No dyebaths logged yet" in proc.stdout
    assert "dyepot dyebaths add --dye madder root --fiber 100 --exhaustion 62" in proc.stdout


def test_empty_harvests_names_the_next_two_commands(home):
    out = run(["harvests"], home).stdout
    assert "harvests species add Madder" in out
    assert "harvests add --species madder --part root --grams 250" in out


def test_empty_mordant_table_points_at_reset(home):
    run(["auth", "status"], home)
    data = journal(home)
    data["mordants"] = []
    (home / "dyepot.json").write_text(json.dumps(data))
    out = run(["mordants"], home).stdout
    assert "No mordants yet" in out
    assert "dyepot mordants reset" in out
    run(["mordants", "reset"], home)
    assert "ALUM" in run(["mordants"], home).stdout


def test_corrupt_journal_exits_4_and_is_not_overwritten(home):
    broken = '{"schema_version": 1, "mordants": ['
    (home / "dyepot.json").write_text(broken)
    proc = run(["mordants"], home, expect=4)
    assert "is not valid JSON - restore a backup or delete it to start fresh" in proc.stderr
    assert (home / "dyepot.json").read_text() == broken


def test_writes_leave_no_temp_file_behind(home):
    run(["mordants"], home)
    run(["mordants", "edit", "ALUM", "--wof", "1:6"], home)
    run(["dyebaths", "add", "--dye", "madder", "--fiber", "100", "--exhaustion", "62"], home)
    assert [path.name for path in home.iterdir()] == ["dyepot.json"]
    assert stat.S_IMODE(os.stat(home / "dyepot.json").st_mode) == 0o600


def test_json_output_is_machine_readable(home):
    payload = json.loads(run(["mordants", "--json"], home).stdout)
    assert [row["code"] for row in payload][0] == "ALUM"
    run(["dyebaths", "add", "--dye", "madder", "--fiber", "100", "--exhaustion", "62"], home)
    entries = json.loads(run(["dyebaths", "--json"], home).stdout)
    assert entries[0]["exhaustion_pct"] == 62.0


def test_version_flag(home):
    assert run(["--version"], home).stdout.strip() == "dyepot 1.0.0"
