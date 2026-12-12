"""The SEL-2414 and the SEL-2440 as two settings families, `2414` and `2440`.

`family_from_relaytype` used to answer None for both, on the grounds that they
are automation hardware rather than protection relays, and a settings
comparator greyed them out. But what a comparison needs is not a protection
function, it is a catalogue of files and a normaliser for them, and the two
models have both: measured on two station RDBs (one design, one as-left in the
field), the four 24xx relays carry the SAME layout as a 7xx -- `set_L.txt`
with `SETnn`/`RSTnn` latches, `SVnn` with `SVnnPU`/`SVnnDO`, `SCnn*` counters,
`OUTnnn`, `TMBnA`, keyword SELOGIC with `#` comments, and a `set_R.txt` of
`SER1..SER4` plus `ALIASn`.

They are two families and not one because they are two different devices: a
transformer monitor and an automation controller share a file layout and
nothing they do. A 2414 against a 2440 is not a comparison anyone wants, and
the 2414 has four settings classes the 2440 does not (`F`, `ACV`, `NP`, and
`HMI` on R502 firmware).
"""

from __future__ import annotations

import pytest

from sellib.selogic.catalog import (
    dialect_for_family,
    family_from_relaytype,
    find_group_by_filename,
    groups_for_family,
    is_relay_device,
)
from sellib.selogic.model import normalize_relay


def _settings(relaytype: str, section: str, lines: list[tuple[str, str]]) -> bytes:
    """One SET_*.TXT the way QuickSet writes it: an [INFO] header, the class
    header, then `KEY,"value"` lines closed by 0x1C before the CRLF."""
    head = f"[INFO]\r\nRELAYTYPE={relaytype}\r\n[{section}]\r\n"
    body = "".join(f'{k},"{v}"\x1c\r\n' for k, v in lines)
    return (head + body).encode("latin-1")


def _relay(tmp_path, relaytype: str, files: dict[str, tuple[str, list[tuple[str, str]]]]):
    relay_dir = tmp_path / "Relays" / "TR01"
    relay_dir.mkdir(parents=True)
    for fname, (section, lines) in files.items():
        (relay_dir / fname).write_bytes(_settings(relaytype, section, lines))
    return relay_dir


# -- the families -----------------------------------------------------------

@pytest.mark.parametrize("relaytype,family", [
    ("SEL-2414", "2414"), ("2414", "2414"),
    ("SEL-2440", "2440"), ("2440", "2440"),
])
def test_a_2414_and_a_2440_are_each_a_family(relaytype, family):
    """Both spellings occur: `[INFO]` says `SEL-2440`, and `sellib.rdb` hands
    the comparator the model without its prefix, `2440`."""
    assert family_from_relaytype(relaytype) == family
    assert is_relay_device(relaytype) is True


def test_a_2414_and_a_2440_are_not_the_same_family():
    """The comparator compares relays of ONE family. Fails if the two models
    are folded into one family again: a transformer monitor would be offered
    side by side with an automation controller."""
    assert family_from_relaytype("SEL-2414") != family_from_relaytype("SEL-2440")


@pytest.mark.parametrize("relaytype", ["SEL-2032", "SEL-2411", "SEL-2488", "SEL-2730M", "SEL-24140"])
def test_another_2xxx_model_still_has_no_family(relaytype):
    """Only the two models whose files were read are claimed. A communications
    processor, a clock or a switch has no settings these catalogues describe,
    and even the SEL-2411, a sibling controller, was never measured."""
    assert family_from_relaytype(relaytype) is None
    assert is_relay_device(relaytype) is False


@pytest.mark.parametrize("family", ["2414", "2440"])
def test_the_24xx_families_speak_keyword_selogic(family):
    assert dialect_for_family(family) == "keyword"


# -- the catalogues ---------------------------------------------------------

# Every settings file the measured relays carry, spelled as QuickSet spells
# it. The keys are the classes each relay's own `Cfg.txt` lists under
# `[CLASSES]`, plus `HMI`, which the R502 2414 writes without listing.
_FILES_2440 = {
    "set_1.txt": "1", "set_L.txt": "L", "set_G.txt": "G", "set_R.txt": "R",
    "set_P1.txt": "P1", "set_P2.txt": "P2", "set_P3.txt": "P3",
    "set_PF.txt": "PF",
    "set_D1.txt": "D1", "set_D2.txt": "D2", "set_D3.txt": "D3",
}
_FILES_2414 = {
    **_FILES_2440,
    "set_F.txt": "F", "set_ACV.txt": "ACV", "set_NP.txt": "NP",
    "SET_HMI.TXT": "HMI",
}


@pytest.mark.parametrize("family,fname,key", sorted(
    [("2414", f, k) for f, k in _FILES_2414.items()]
    + [("2440", f, k) for f, k in _FILES_2440.items()]))
def test_every_file_a_24xx_carries_has_a_tab(family, fname, key):
    """A file the catalogue does not list is skipped by `normalize_relay`
    without a word, so a missing entry would be a tab that silently never
    appears rather than an error."""
    group = find_group_by_filename(family, fname)
    assert group is not None, f"{fname} sem grupo no catálogo {family}"
    assert group.key == key


@pytest.mark.parametrize("family,files", [("2414", _FILES_2414), ("2440", _FILES_2440)])
def test_each_catalogue_is_exactly_what_its_model_carries(family, files):
    """No tab the model never writes: a 2440 offered `Variaveis Analogicas de
    Controle` would show a tab that can only ever be empty."""
    assert {g.key for g in groups_for_family(family)} == set(files.values())


@pytest.mark.parametrize("family", ["2414", "2440"])
def test_only_the_logic_file_is_parsed_as_slots(family):
    logic = {g.key for g in groups_for_family(family) if g.has_logic}
    assert logic == {"L"}


# -- the normaliser ---------------------------------------------------------

def test_a_2440s_logic_normalises_the_way_a_7xxs_does(tmp_path):
    """Lines taken from the field 2440: a latch, a timer with its pickup, and
    an output. The comparison works on these canonical variables, not on the
    slots, so a latch whose SET and RST are split across two lines has to come
    back as ONE variable with both fields."""
    relay_dir = _relay(tmp_path, "SEL-2440", {"set_L.txt": ("L", [
        ("ELAT", "4"),
        ("SET01", "R_TRIG VB001 AND NOT LT01 # VF EM AUTOMATICO"),
        ("RST01", "R_TRIG VB002 AND LT01 # VF EM MANUAL"),
        ("SV02", "IN310 # MOTOR EM MARCHA"),
        ("SV02PU", "0.000"),
        ("SV02DO", "0.000"),
        ("OUT101", "LT01"),
        ("TMB1A", "NA"),
    ])})

    model = normalize_relay(relay_dir, "2440")

    assert model.family == "2440"
    assert model.dialect == "keyword"
    assert model.relaytype == "SEL-2440"
    variables = model.groups["L"].variables
    lt01 = variables["LT01"]
    assert lt01.kind == "latch"
    assert [f.name for f in lt01.fields] == ["set", "reset"]
    assert lt01.get_field("set").body == "R_TRIG VB001 AND NOT LT01"
    assert lt01.get_field("set").comment == "VF EM AUTOMATICO"
    sv02 = variables["SV02"]
    assert sv02.kind == "timer"
    assert {f.name for f in sv02.fields} == {"input", "pickup", "dropout"}
    assert variables["OUT101"].kind == "direct"
    assert variables["ELAT"].get_field("value").kind == "number"


def test_a_2414s_aliases_are_grouped_by_word_bit(tmp_path):
    """`set_R.txt` on a 24xx is the 7xx shape: an alias belongs to the word
    bit it names, not to the slot it sits in, so two relays that put the same
    alias in different slots still line up."""
    relay_dir = _relay(tmp_path, "SEL-2414", {"set_R.txt": ("R", [
        ("SER1", "LT01,LT02"),
        ("EALIAS", "1"),
        ("ALIAS1", "LT02 AUTO_MAN AUTOMATICO MANUAL"),
        ("ALIAS2", "NA"),
    ])})

    variables = normalize_relay(relay_dir, "2414").groups["R"].variables

    assert variables["SER1"].kind == "ser_list"
    assert "ALIAS1" not in variables and "ALIAS2" not in variables
    alias = variables["LT02"]
    assert alias.kind == "ser_item"
    assert alias.get_field("alias_nome").raw == "AUTO_MAN"
    assert alias.get_field("slot").raw == "1"


def test_a_2414s_front_panel_logic_is_still_compared_as_logic(tmp_path):
    """`set_F.txt` is not slot-parsed, but its LED equations are SELOGIC, and
    the generic fallback must still recognise them as logic -- or two LEDs
    written in a different order would read as different."""
    relay_dir = _relay(tmp_path, "SEL-2414", {"set_F.txt": ("F", [
        ("T01_LED", "SV51T OR SV52T # SINALIZACAO SUBTENSAO OU SOBRETENSAO"),
        ("T01_LEDC", "R"),
    ])})

    variables = normalize_relay(relay_dir, "2414").groups["F"].variables

    assert variables["T01_LED"].get_field("value").kind == "logic"
