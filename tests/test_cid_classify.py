"""Short-address differences between a CID and its SCD, sorted into three.

py61850's compare hands back every DAI whose short address differs as a
plain `(ref, a, b)` row and takes no view on what the value means. On the
reference station only the six 487E-3 carry any -- 491 rows -- and they are
two different things that must not be classed together:

- **Remote bits behind 61850 controls** (140 rows). The `Oper.ctlVal` pair
  is reversed (`db:RB02:RB01` -> `db:RB01:RB02`) and `stVal` moves to the
  other bit, so a 61850 operate now pulses a different remote bit. The remap
  was made on site on purpose and the SCD never caught up; it is always a
  finding, never noise, and nothing here may ever soften that.
- **LGOS slot renumbering** (`db:GBFO1` -> `db:GBFO2`). The subscription list
  was reindexed and every short address of one supervision LN shifted by the
  same amount as its subscription's `index`. That is noise -- the LN still
  supervises the same publisher -- but ONLY when the index change is there to
  prove it: 209 rows on two relays. A third relay's 114 LGOS and 28 LSVS rows
  follow the very same pattern with no index change behind them, and stay
  unexplained. The proof is not relaxed for them.

Everything else is "other": SEL bookkeeping a person may still want to see.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from py61850.scl import SclDocument

from sellib.cid import (
    DIFFERENT,
    MAX_BLOCK_BYTES,
    MAX_BLOCK_ELEMENTS,
    MAX_NESTING,
    MAX_PATH,
    ONLY_B,
    CidError,
    FieldDiff,
    PrivateDiff,
    RemoteBitChange,
    Renumbering,
    classify_short_addresses,
    compare_privates,
)

FIXTURES = Path(__file__).parent / "fixtures"


@dataclass(frozen=True)
class _Difference:
    """The shape of `py61850.scl.compare.ShortAddressDifference`, which this
    library must not import: a frozen record with `ref`, `a` and `b`."""
    ref: str
    a: str | None
    b: str | None


def _goose(cb: str, publisher: str, a: str | None, b: str | None,
           verdict: str = DIFFERENT) -> PrivateDiff:
    return PrivateDiff("SEL_GooseSubscription", "", (cb, publisher), verdict,
                       (FieldDiff("index", a, b),))


def _sv(cb_ref: str, a: str | None, b: str | None) -> PrivateDiff:
    return PrivateDiff("SEL_SVSubscription", "", (cb_ref,), DIFFERENT,
                       (FieldDiff("index", a, b),))


# One LGOS LN whose every short address moved from slot 3 to slot 5. The
# prefix ends in a digit, as Architect's do (`QMUB3_MU2_5LGOS1`).
LGOS_3_TO_5 = [
    ("CFG/PUB_1_5LGOS3.NdsCom.stVal", "db:GNCM3", "db:GNCM5"),
    ("CFG/PUB_1_5LGOS3.BufOvflCnt.stVal", "db:GBFO3", "db:GBFO5"),
    ("CFG/PUB_1_5LGOS3.St.stVal", "db:GST3", "db:GST5"),
]

LSVS_1_TO_2 = [
    ("CFG/LSVS1.NdsCom.stVal", "db:SNCM1", "db:SNCM2"),
    ("CFG/LSVS1.St.stVal", "db:SST1", "db:SST2"),
]

_LN_NAME = re.compile(r"(.*?)([A-Z]{4})(\d*)")
_SCL = '<SCL xmlns="http://www.iec.ch/61850/2003/SCL">{}</SCL>'


def _ied(dais, name: str = "R") -> str:
    """An IED holding every `(ref, address)` as a `DOI`/`SDI`/`DAI` path
    under its LN, the address its `sAddr`, `None` for a DAI with none."""
    lds: dict = {}
    for ref, address in dais:
        ln_ref, *path = ref.split(".")
        ld, ln = ln_ref.split("/")
        node = lds.setdefault(ld, {}).setdefault(ln, {})
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = address

    def render(tree, tag):
        out = []
        for part, value in tree.items():
            name, _, ix = part.rstrip(")").partition("(")
            at = f' name="{name}"' + (f' ix="{ix}"' if ix else "")
            if isinstance(value, dict):
                out.append(f"<{tag}{at}>{render(value, 'SDI')}</{tag}>")
            else:
                address = "" if value is None else f' sAddr="{value}"'
                out.append(f"<DAI{at}{address}/>")
        return "".join(out)

    devices = []
    for ld, lns in lds.items():
        nodes = []
        for ln, dois in lns.items():
            prefix, ln_class, inst = _LN_NAME.fullmatch(ln).groups()
            nodes.append(f'<LN prefix="{prefix}" lnClass="{ln_class}" inst="{inst}" '
                         f'lnType="T">{render(dois, "DOI")}</LN>')
        devices.append(f'<LDevice inst="{ld}">{"".join(nodes)}</LDevice>')
    return (f'<IED name="{name}"><AccessPoint name="S1"><Server>{"".join(devices)}'
            "</Server></AccessPoint></IED>")


def _scl(ieds: str) -> SclDocument:
    return SclDocument(ET.fromstring(_SCL.format(ieds)))


def _pair(rows, also=()) -> tuple[SclDocument, SclDocument]:
    """The two documents `rows` came from: every row's DAI on both sides,
    and `also`, `(ref, a, b)` more DAIs that are no row -- the same address
    on both sides, say, which no compare reports."""
    every = [*rows, *also]
    return (_scl(_ied([(ref, a) for ref, a, _ in every])),
            _scl(_ied([(ref, b) for ref, _, b in every])))


def _classify(rows, privates, also=()):
    """Classified with both documents to read whole LNs from."""
    a, b = _pair(rows, also)
    return classify_short_addresses(rows, privates, a, b, ied_a="R")


class TestControlRemoteBits:
    def test_a_reversed_ctlVal_pair_is_a_control_finding(self):
        row = ("CON/RB1GGIO1.SPCSO02.Oper.ctlVal", "db:RB02:RB01", "db:RB01:RB02")
        got = classify_short_addresses([row], [])
        assert got.control == (RemoteBitChange(
            ref=row[0], a="db:RB02:RB01", b="db:RB01:RB02", attribute="ctlVal",
            bits_a=("RB02", "RB01"), bits_b=("RB01", "RB02")),)
        assert got.renumbered == ()
        assert got.other == ()

    def test_a_moved_stVal_is_a_control_finding(self):
        row = ("CON/RB1GGIO1.SPCSO02.stVal", "db:RB02", "db:RB01")
        (change,) = classify_short_addresses([row], []).control
        assert change.attribute == "stVal"
        assert (change.bits_a, change.bits_b) == (("RB02",), ("RB01",))

    def test_a_lone_stVal_with_no_ctlVal_row_beside_it_is_still_a_finding(self):
        """Two relays carried exactly one such row each: the rule cannot need
        a ctlVal and an stVal of one DO to arrive together."""
        got = classify_short_addresses(
            [("CON/RB2GGIO1.SPCSO01.stVal", "db:RB09", "db:RB10")], [])
        assert len(got.control) == 1

    def test_a_remote_bit_change_is_never_noise_whatever_the_privates_say(self):
        """Even beside a subscription index change, a remote bit is a finding."""
        row = ("CON/RB1GGIO1.SPCSO01.stVal", "db:RB01", "db:RB02")
        got = classify_short_addresses([row], [_goose("CFG/GoSB01", "PUB_1", "1", "2")])
        assert [c.ref for c in got.control] == [row[0]]
        assert got.renumbered == ()

    def test_control_findings_come_back_in_ref_order(self):
        rows = [("CON/RB1GGIO1.SPCSO02.stVal", "db:RB02", "db:RB01"),
                ("CON/RB1GGIO1.SPCSO02.Oper.ctlVal", "db:RB02:RB01", "db:RB01:RB02")]
        got = classify_short_addresses(rows, [])
        assert [c.ref for c in got.control] == sorted(r[0] for r in rows)

    def test_a_name_that_merely_contains_RB_is_not_a_remote_bit(self):
        """`87RB` is the 487E's restrained-differential element, not a remote
        bit, and it sits on a status `general`."""
        row = ("PRO/D87RB1PDIF1.Op.general", "db:87RB", "db:87RB2")
        got = classify_short_addresses([row], [])
        assert got.control == ()
        assert got.other == (row,)

    def test_a_ctlVal_that_is_not_a_remote_bit_is_other(self):
        row = ("CON/VBGGIO1.SPCSO01.Oper.ctlVal", "db:VB001:VB002", "db:VB002:VB001")
        assert classify_short_addresses([row], []).other == (row,)

    def test_a_remote_bit_on_another_attribute_is_other(self):
        row = ("CON/RB1GGIO1.SPCSO01.q", "db:RB01", "db:RB02")
        assert classify_short_addresses([row], []).other == (row,)

    def test_a_remote_bit_on_one_side_only_is_a_control_finding(self):
        """The SCD's status had no address and the relay's reads a remote bit:
        what the control reports changed all the same."""
        row = ("CON/RB1GGIO1.SPCSO01.stVal", None, "db:RB01")
        (change,) = classify_short_addresses([row], []).control
        assert (change.a, change.b, change.bits_a, change.bits_b) == (None, "db:RB01", (), ("RB01",))

    def test_a_ctlVal_remapped_off_its_remote_bits_is_a_control_finding(self):
        """Requiring both sides to name remote bits sent a remap AWAY from
        them to `other`, which is the one place a finding must never land."""
        row = ("CON/RB1GGIO1.SPCSO01.Oper.ctlVal", "db:RB02:RB01", "db:VB002:VB001")
        got = classify_short_addresses([row], [])
        assert got.control == (RemoteBitChange(
            ref=row[0], a="db:RB02:RB01", b="db:VB002:VB001", attribute="ctlVal",
            bits_a=("RB02", "RB01"), bits_b=()),)
        assert got.other == ()

    def test_an_stVal_remapped_onto_a_remote_bit_is_a_control_finding(self):
        row = ("CON/RB1GGIO1.SPCSO01.stVal", "db:VB001", "db:RB01")
        (change,) = classify_short_addresses([row], []).control
        assert (change.bits_a, change.bits_b) == ((), ("RB01",))

    def test_an_address_naming_a_remote_bit_among_others_names_a_remote_bit(self):
        row = ("CON/RB1GGIO1.SPCSO01.stVal", "db:VB001", "db:VB002|RB03")
        (change,) = classify_short_addresses([row], []).control
        assert change.bits_b == ("RB03",)

    def test_the_prefix_and_the_names_are_read_in_any_case(self):
        """Names were upper-cased and the `db:` prefix was not, so `DB:rb02`
        was no remote bit at all."""
        row = ("CON/RB1GGIO1.SPCSO01.stVal", "DB:rb02", "Db:Rb01")
        (change,) = classify_short_addresses([row], []).control
        assert (change.bits_a, change.bits_b) == (("RB02",), ("RB01",))


class TestRenumbering:
    def test_a_proven_lgos_renumbering_is_noise_with_its_evidence(self):
        evidence = _goose("CFG/GoSB01", "PUB_1", "3", "5")
        got = _classify(LGOS_3_TO_5, [evidence])
        assert got.renumbered == (Renumbering(
            ln="CFG/PUB_1_5LGOS3", ln_class="LGOS", slot_a=3, slot_b=5,
            rows=tuple(sorted(LGOS_3_TO_5)), evidence=evidence),)
        assert got.control == ()
        assert got.other == ()

    def test_the_same_pattern_with_no_index_change_stays_other(self):
        """The third relay's case: the shift is there, the proof is not."""
        got = _classify(LGOS_3_TO_5, [])
        assert got.renumbered == ()
        assert got.other == tuple(sorted(LGOS_3_TO_5))

    def test_an_index_present_on_one_side_only_is_not_evidence(self):
        """`index` absent in the SCD and 5 on the relay says where the
        subscription is now, not where it came from."""
        for evidence in (_goose("CFG/GoSB01", "PUB_1", None, "5"),
                         _goose("CFG/GoSB01", "PUB_1", None, "5", ONLY_B)):
            got = _classify(LGOS_3_TO_5, [evidence])
            assert got.renumbered == ()
            assert len(got.other) == 3

    def test_an_index_change_that_does_not_match_the_shift_is_not_evidence(self):
        got = _classify(LGOS_3_TO_5, [_goose("CFG/GoSB01", "PUB_1", "3", "6")])
        assert got.renumbered == ()

    def test_two_subscriptions_claiming_one_shift_prove_nothing(self):
        """Indices are unique per side, so two subscriptions both going 3 -> 5
        is a broken file, and ambiguity is not proof."""
        got = _classify(LGOS_3_TO_5, [
            _goose("CFG/GoSB01", "PUB_1", "3", "5"),
            _goose("CFG/GoSB09", "PUB_9", "3", "5")])
        assert got.renumbered == ()

    def test_one_row_off_the_shared_shift_leaves_the_whole_ln_unproven(self):
        rows = [*LGOS_3_TO_5, ("CFG/PUB_1_5LGOS3.LastStNum.stVal", "db:GLST3", "db:GLST6")]
        got = _classify(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.renumbered == ()
        assert got.other == tuple(sorted(rows))

    def test_one_row_that_changes_its_name_leaves_the_whole_ln_unproven(self):
        rows = [*LGOS_3_TO_5, ("CFG/PUB_1_5LGOS3.LastStNum.stVal", "db:GLST3", "db:GST5")]
        got = _classify(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.renumbered == ()

    def test_one_one_sided_row_leaves_the_whole_ln_unproven(self):
        rows = [*LGOS_3_TO_5, ("CFG/PUB_1_5LGOS3.LastStNum.stVal", None, "db:GLST5")]
        got = _classify(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.renumbered == ()
        assert len(got.other) == 4

    def test_lsvs_without_sv_index_evidence_stays_other(self):
        """A GOOSE subscription going 1 -> 2 is not evidence for an SV
        supervision LN, and an SV `index` the SCD does not carry is not
        evidence either."""
        got = _classify(LSVS_1_TO_2, [
            _goose("CFG/GoSB01", "PUB_1", "1", "2"),
            _sv("MU_1CFG/LLN0$MS$SVPB01", None, "2")])
        assert got.renumbered == ()
        assert got.other == tuple(sorted(LSVS_1_TO_2))

    def test_lsvs_with_sv_index_evidence_is_renumbered(self):
        evidence = _sv("MU_1CFG/LLN0$MS$SVPB01", "1", "2")
        (group,) = _classify(LSVS_1_TO_2, [evidence]).renumbered
        assert (group.ln, group.ln_class, group.slot_a, group.slot_b) == ("CFG/LSVS1", "LSVS", 1, 2)
        assert group.evidence == evidence

    def test_the_privates_may_be_any_iterable_read_once(self):
        """Two LNs each need their evidence; a generator handed in must not
        be spent by the first."""
        rows = [*LGOS_3_TO_5, *LSVS_1_TO_2]
        privates = (d for d in (_goose("CFG/GoSB01", "PUB_1", "3", "5"),
                                _sv("MU_1CFG/LLN0$MS$SVPB01", "1", "2")))
        got = classify_short_addresses(iter(rows), privates, *_pair(rows), ied_a="R")
        assert [g.ln for g in got.renumbered] == ["CFG/LSVS1", "CFG/PUB_1_5LGOS3"]

    def test_one_index_move_cannot_prove_two_lns(self):
        """Two LNs shifting 3 -> 5 beside one subscription going 3 -> 5: the
        SCD would have had both on slot 3, and nothing says which of them the
        subscription supervises. Proving either, by ref order or otherwise,
        is the unproven case passed off as noise."""
        second = [(r.replace("PUB_1_5LGOS3", "PUB_7_5LGOS9"), a, b)
                  for r, a, b in LGOS_3_TO_5]
        got = _classify([*LGOS_3_TO_5, *second],
                                       [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.renumbered == ()
        assert len(got.other) == 6

    def test_one_shift_on_an_lgos_and_an_lsvs_is_no_contest(self):
        """Their evidence is of different types, so each has its own."""
        lsvs = [(r.replace("LSVS1", "LSVS3"), a.replace("1", "3"), b.replace("2", "5"))
                for r, a, b in LSVS_1_TO_2]
        got = _classify([*LGOS_3_TO_5, *lsvs], [
            _goose("CFG/GoSB01", "PUB_1", "3", "5"),
            _sv("MU_1CFG/LLN0$MS$SVPB01", "3", "5")])
        assert [(g.ln, g.slot_a, g.slot_b) for g in got.renumbered] == [
            ("CFG/LSVS3", 3, 5), ("CFG/PUB_1_5LGOS3", 3, 5)]
        assert got.other == ()

    def test_lgos_rows_are_not_proven_by_an_sv_index(self):
        got = _classify(LGOS_3_TO_5, [_sv("MU_1CFG/LLN0$MS$SVPB01", "3", "5")])
        assert got.renumbered == ()

    def test_the_same_shift_on_another_ln_class_is_other(self):
        """Only the two supervision classes are renumbered by a reindex."""
        rows = [("CFG/GOSGGIO3.Ind1.stVal", "db:GNCM3", "db:GNCM5")]
        got = _classify(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.other == tuple(rows)


class TestTheWholeLnMoved:
    """The rows are only the DAIs whose address differs, so an LN half of
    whose addresses moved -- the other half still on the old slot -- showed
    only the moved half, and that half alone made the proof. Now the proof
    reads every addressed `SDI`/`DAI` of the LN in both documents itself, and
    the rows must be exactly those: every one moved, the same way."""

    EVIDENCE = _goose("CFG/GoSB01", "PUB_1", "3", "5")
    UNMOVED = ("CFG/PUB_1_5LGOS3.LastStNum.stVal", "db:GLST3", "db:GLST3")

    def test_an_ln_that_only_half_moved_is_not_renumbered(self):
        got = _classify(LGOS_3_TO_5, [self.EVIDENCE], also=[self.UNMOVED])
        assert got.renumbered == ()
        assert got.other == tuple(sorted(LGOS_3_TO_5))

    def test_an_address_on_one_side_only_that_no_row_carries_proves_nothing(self):
        got = _classify(LGOS_3_TO_5, [self.EVIDENCE],
                        also=[("CFG/PUB_1_5LGOS3.LastStNum.stVal", None, "db:GLST5")])
        assert got.renumbered == ()

    def test_a_dai_on_one_side_only_proves_nothing(self):
        a, _ = _pair(LGOS_3_TO_5, also=[self.UNMOVED])
        _, b = _pair(LGOS_3_TO_5)
        got = classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], a, b, ied_a="R")
        assert got.renumbered == ()

    def test_rows_the_documents_do_not_bear_out_prove_nothing(self):
        moved = [(r, a, b.replace("5", "6") if "BufOvfl" in r else b) for r, a, b in LGOS_3_TO_5]
        a, b = _pair(moved)
        got = classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], a, b, ied_a="R")
        assert got.renumbered == ()

    def test_without_the_documents_no_ln_is_proven(self):
        """Rows alone cannot say whether they are the whole LN. Plain tuples
        still classify: controls and the rest are as before."""
        control = ("CON/RB1GGIO1.SPCSO01.stVal", "db:RB01", "db:RB02")
        got = classify_short_addresses([*LGOS_3_TO_5, control], [self.EVIDENCE])
        assert got.renumbered == ()
        assert got.other == tuple(sorted(LGOS_3_TO_5))
        assert [c.ref for c in got.control] == [control[0]]

    def test_an_ln_missing_from_a_document_stays_other(self):
        """The relay's CID on the reference station names its LGOS with a
        prefix the SCD's does not carry: no LN of that name to read."""
        a, _ = _pair(LGOS_3_TO_5)
        _, b = _pair([(r.replace("PUB_1_5", "QPC1_"), x, y) for r, x, y in LGOS_3_TO_5])
        got = classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], a, b, ied_a="R")
        assert got.renumbered == ()

    @pytest.mark.parametrize("twice", ["ln", "dai"])
    def test_what_is_written_twice_cannot_be_read_whole(self, twice):
        a, b = _pair(LGOS_3_TO_5)
        ied = _ied([(r, y) for r, _, y in LGOS_3_TO_5])
        if twice == "ln":
            ln = ied[ied.index("<LN "):ied.index("</LN>") + 5]
            ied = ied.replace(ln, ln + ln)
        else:
            # The first copy, which py61850 reads, did not move; the second,
            # which a dict built in order would keep, did.
            ied = ied.replace('<DAI name="stVal" sAddr="db:GST5"/>',
                              '<DAI name="stVal" sAddr="db:GST3"/><DAI name="stVal" sAddr="db:GST5"/>')
        got = classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], a, _scl(ied), ied_a="R")
        assert got.renumbered == ()

    def test_an_address_on_an_sdi_is_part_of_the_ln(self):
        """py61850 reads a short address on an `SDI` as on a `DAI`; one that
        stayed put on the old slot is half the LN not moving."""
        def doc(x):
            return _scl(_ied([(r, y if x == "a" else z) for r, y, z in LGOS_3_TO_5]).replace(
                '<DOI name="St">', '<DOI name="St"><SDI name="q" sAddr="db:GQ3"/>'))
        got = classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], doc("a"), doc("b"),
                                       ied_a="R")
        assert got.renumbered == ()

    def test_an_array_element_and_an_sdi_are_named_as_py61850_names_them(self):
        rows = [("CFG/PUB_1_5LGOS3.St.stVal", "db:GST3", "db:GST5"),
                ("CFG/PUB_1_5LGOS3.Sim.ent(2).stVal", "db:GSIM3", "db:GSIM5")]
        assert len(_classify(rows, [self.EVIDENCE]).renumbered) == 1

    def test_the_ied_names_may_differ(self):
        a = _scl(_ied([(r, x) for r, x, _ in LGOS_3_TO_5], name="REL_X"))
        b = _scl(_ied([(r, y) for r, _, y in LGOS_3_TO_5], name="REL_Y"))
        got = classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], a, b,
                                       ied_a="REL_X", ied_b="REL_Y")
        assert len(got.renumbered) == 1

    def test_an_ied_missing_from_either_document_is_an_error(self):
        a, b = _pair(LGOS_3_TO_5)
        with pytest.raises(KeyError):
            classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], a, b, ied_a="NOPE")
        with pytest.raises(KeyError):
            classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], a, b,
                                     ied_a="R", ied_b="NOPE")

    def test_one_document_or_no_ied_name_is_a_mistake_not_an_answer(self):
        a, b = _pair(LGOS_3_TO_5)
        for args, kwargs in (((a,), {"ied_a": "R"}), ((a, b), {})):
            with pytest.raises(TypeError, match="documentos"):
                classify_short_addresses(LGOS_3_TO_5, [self.EVIDENCE], *args, **kwargs)


class TestReadingAnLnIsBounded:
    """The LN is read out of a file that came off the network, as a Private
    block is, and under the same limits. Measured on the reference SCD and a
    relay's CID: a supervision LN is at most 115 elements and 4 levels deep,
    with 40 addressed DAIs and a 39-character ref."""

    EVIDENCE = TestTheWholeLnMoved.EVIDENCE

    @staticmethod
    def _doc(dois: str, name: str = "PUB_1_5LGOS3") -> SclDocument:
        prefix, ln_class, inst = _LN_NAME.fullmatch(name).groups()
        return _scl('<IED name="R"><AccessPoint name="S1"><Server><LDevice inst="CFG">'
                    f'<LN prefix="{prefix}" lnClass="{ln_class}" inst="{inst}" lnType="T">'
                    f"{dois}</LN></LDevice></Server></AccessPoint></IED>")

    def _classify(self, rows, a_dois, b_dois):
        return classify_short_addresses(rows, [self.EVIDENCE], self._doc(a_dois),
                                        self._doc(b_dois), ied_a="R")

    def test_an_ln_at_the_element_limit_is_read_and_one_past_it_is_refused(self):
        row = ("CFG/PUB_1_5LGOS3.St.stVal", "db:GST3", "db:GST5")
        filler = "<DOI name=\"F\"/>"

        def dois(address, n):
            return f'<DOI name="St"><DAI name="stVal" sAddr="{address}"/></DOI>' + filler * n
        assert len(self._classify([row], dois("db:GST3", MAX_BLOCK_ELEMENTS - 2),
                                  dois("db:GST5", MAX_BLOCK_ELEMENTS - 2)).renumbered) == 1
        with pytest.raises(CidError):
            self._classify([row], dois("db:GST3", MAX_BLOCK_ELEMENTS - 1),
                           dois("db:GST5", 0))

    def test_a_ref_at_the_path_limit_is_read_and_one_past_it_is_refused(self):
        """`CFG/PUB_1_5LGOS3.` is 17 characters and `.stVal` 6; the DOI's
        name is the rest."""
        def rows_and_dois(n):
            name = "D" * n
            row = (f"CFG/PUB_1_5LGOS3.{name}.stVal", "db:GST3", "db:GST5")
            return [row], *(f'<DOI name="{name}"><DAI name="stVal" sAddr="{x}"/></DOI>'
                            for x in row[1:])
        rows, a, b = rows_and_dois(MAX_PATH - 23)
        assert len(rows[0][0]) == MAX_PATH
        assert len(self._classify(rows, a, b).renumbered) == 1
        with pytest.raises(CidError):
            self._classify(*rows_and_dois(MAX_PATH - 22))

    def test_an_ln_nested_to_the_limit_is_read_and_one_past_it_is_refused(self):
        """The DOI is level 1 below the LN, each SDI one more, the DAI last."""
        def rows_and_dois(levels):
            path = "St" + ".s" * (levels - 2) + ".stVal"
            row = (f"CFG/PUB_1_5LGOS3.{path}", "db:GST3", "db:GST5")

            def dois(x):
                return ('<DOI name="St">' + '<SDI name="s">' * (levels - 2)
                        + f'<DAI name="stVal" sAddr="{x}"/>' + "</SDI>" * (levels - 2) + "</DOI>")
            return [row], dois(row[1]), dois(row[2])
        assert len(self._classify(*rows_and_dois(MAX_NESTING)).renumbered) == 1
        with pytest.raises(CidError):
            self._classify(*rows_and_dois(MAX_NESTING + 1))

    def test_an_ln_at_its_byte_budget_is_read_and_one_byte_past_it_is_refused(self):
        """The budget is every ref built and every address read. A DOI's ref
        is `CFG/PUB_1_5LGOS3.` (17) and its name; `St`, its `stVal` and the
        address cost 19 + 25 + 7. Empty DOIs of 1,007-character names, 1,024
        bytes each, make up the rest, the last one cut to land on the limit."""
        row = ("CFG/PUB_1_5LGOS3.St.stVal", "db:GST3", "db:GST5")
        st = '<DOI name="St"><DAI name="stVal" sAddr="{}"/></DOI>'
        full, left = divmod(MAX_BLOCK_BYTES - 51, 1024)

        def dois(extra):
            return (st.format(row[1]) + f'<DOI name="{"D" * 1007}"/>' * full
                    + f'<DOI name="{"D" * (left - 17 + extra)}"/>')
        assert full < MAX_BLOCK_ELEMENTS and 17 < left     # the sizes below fit
        assert len(self._classify([row], dois(0), st.format(row[2])).renumbered) == 1
        with pytest.raises(CidError):
            self._classify([row], dois(1), st.format(row[2]))


class TestInputShapes:
    def test_rows_shaped_like_py61850s_records_are_read(self):
        """What `compare_ied(...).short_addresses` holds: frozen records with
        `.ref`, `.a` and `.b`, not tuples. Unpacking one raised TypeError."""
        control = ("CON/RB1GGIO1.SPCSO02.Oper.ctlVal", "db:RB02:RB01", "db:RB01:RB02")
        unrelated = ("PRO/P1PTOC1.Op.general", "db:51P1T", None)
        tuples = [control, *LGOS_3_TO_5, unrelated]
        rows = [_Difference(*r) for r in tuples]
        got = classify_short_addresses(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")],
                                       *_pair(tuples), ied_a="R")
        assert [c.ref for c in got.control] == [control[0]]
        assert got.renumbered[0].rows == tuple(sorted(LGOS_3_TO_5))
        assert got.other == (unrelated,)

    def test_tuples_and_records_may_be_mixed(self):
        rows = [_Difference("PRO/B.Op.general", "db:X", "db:Y"),
                ("PRO/A.Op.general", "db:X", "db:Y")]
        assert classify_short_addresses(rows, []).other == (
            ("PRO/A.Op.general", "db:X", "db:Y"), ("PRO/B.Op.general", "db:X", "db:Y"))


class TestOther:
    def test_an_unrelated_sAddr_change_is_other(self):
        row = ("PRO/P1PTOC1.Op.general", "db:51P1T", "db:51P2T")
        got = classify_short_addresses([row], [])
        assert got == type(got)(control=(), renumbered=(), other=(row,))

    def test_other_rows_come_back_in_ref_order(self):
        rows = [("PRO/Z.Op.general", "db:B", "db:C"), ("PRO/A.Op.general", "db:B", "db:C")]
        assert classify_short_addresses(rows, []).other == tuple(sorted(rows))


class TestWithThePrivateComparison:
    def test_the_private_comparison_of_a_real_pair_feeds_the_proof(self):
        """End to end on the fixture pair: PUB_1's subscription went from
        index 3 to 5 between the SCD and the relay, which proves its LGOS
        moving 3 -> 5; MU_1's SV index is absent from the SCD, which proves
        nothing for its LSVS."""
        scd = SclDocument.parse(FIXTURES / "cid_reference.scd")
        cid = SclDocument.parse(FIXTURES / "cid_device.cid")
        privates = compare_privates(scd, cid, ied_a="REL_A")
        got = classify_short_addresses([*LGOS_3_TO_5, *LSVS_1_TO_2], privates,
                                       scd, cid, ied_a="REL_A")
        assert [g.ln for g in got.renumbered] == ["CFG/PUB_1_5LGOS3"]
        assert got.renumbered[0].evidence.identity == ("CFG/GoSB01", "PUB_1")
        assert got.other == tuple(sorted(LSVS_1_TO_2))

    def test_rows_sharing_a_ref_with_an_absent_side_still_sort(self):
        """`None` is "absent on that side" and does not compare with a string;
        two rows of one ref used to crash the sort with a TypeError."""
        rows = [("PRO/A.Op.general", "db:B", None), ("PRO/A.Op.general", None, "db:B")]
        assert classify_short_addresses(rows, []).other == (rows[1], rows[0])
