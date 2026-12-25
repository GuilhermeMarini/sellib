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

from dataclasses import dataclass
from pathlib import Path

from py61850.scl import SclDocument

from sellib.cid import (
    DIFFERENT,
    ONLY_B,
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

    def test_a_remote_bit_present_on_one_side_only_is_other(self):
        row = ("CON/RB1GGIO1.SPCSO01.stVal", None, "db:RB01")
        assert classify_short_addresses([row], []).other == (row,)


class TestRenumbering:
    def test_a_proven_lgos_renumbering_is_noise_with_its_evidence(self):
        evidence = _goose("CFG/GoSB01", "PUB_1", "3", "5")
        got = classify_short_addresses(LGOS_3_TO_5, [evidence])
        assert got.renumbered == (Renumbering(
            ln="CFG/PUB_1_5LGOS3", ln_class="LGOS", slot_a=3, slot_b=5,
            rows=tuple(sorted(LGOS_3_TO_5)), evidence=evidence),)
        assert got.control == ()
        assert got.other == ()

    def test_the_same_pattern_with_no_index_change_stays_other(self):
        """The third relay's case: the shift is there, the proof is not."""
        got = classify_short_addresses(LGOS_3_TO_5, [])
        assert got.renumbered == ()
        assert got.other == tuple(sorted(LGOS_3_TO_5))

    def test_an_index_present_on_one_side_only_is_not_evidence(self):
        """`index` absent in the SCD and 5 on the relay says where the
        subscription is now, not where it came from."""
        for evidence in (_goose("CFG/GoSB01", "PUB_1", None, "5"),
                         _goose("CFG/GoSB01", "PUB_1", None, "5", ONLY_B)):
            got = classify_short_addresses(LGOS_3_TO_5, [evidence])
            assert got.renumbered == ()
            assert len(got.other) == 3

    def test_an_index_change_that_does_not_match_the_shift_is_not_evidence(self):
        got = classify_short_addresses(LGOS_3_TO_5, [_goose("CFG/GoSB01", "PUB_1", "3", "6")])
        assert got.renumbered == ()

    def test_two_subscriptions_claiming_one_shift_prove_nothing(self):
        """Indices are unique per side, so two subscriptions both going 3 -> 5
        is a broken file, and ambiguity is not proof."""
        got = classify_short_addresses(LGOS_3_TO_5, [
            _goose("CFG/GoSB01", "PUB_1", "3", "5"),
            _goose("CFG/GoSB09", "PUB_9", "3", "5")])
        assert got.renumbered == ()

    def test_one_row_off_the_shared_shift_leaves_the_whole_ln_unproven(self):
        rows = [*LGOS_3_TO_5, ("CFG/PUB_1_5LGOS3.LastStNum.stVal", "db:GLST3", "db:GLST6")]
        got = classify_short_addresses(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.renumbered == ()
        assert got.other == tuple(sorted(rows))

    def test_one_row_that_changes_its_name_leaves_the_whole_ln_unproven(self):
        rows = [*LGOS_3_TO_5, ("CFG/PUB_1_5LGOS3.LastStNum.stVal", "db:GLST3", "db:GST5")]
        got = classify_short_addresses(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.renumbered == ()

    def test_one_one_sided_row_leaves_the_whole_ln_unproven(self):
        rows = [*LGOS_3_TO_5, ("CFG/PUB_1_5LGOS3.LastStNum.stVal", None, "db:GLST5")]
        got = classify_short_addresses(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.renumbered == ()
        assert len(got.other) == 4

    def test_lsvs_without_sv_index_evidence_stays_other(self):
        """A GOOSE subscription going 1 -> 2 is not evidence for an SV
        supervision LN, and an SV `index` the SCD does not carry is not
        evidence either."""
        got = classify_short_addresses(LSVS_1_TO_2, [
            _goose("CFG/GoSB01", "PUB_1", "1", "2"),
            _sv("MU_1CFG/LLN0$MS$SVPB01", None, "2")])
        assert got.renumbered == ()
        assert got.other == tuple(sorted(LSVS_1_TO_2))

    def test_lsvs_with_sv_index_evidence_is_renumbered(self):
        evidence = _sv("MU_1CFG/LLN0$MS$SVPB01", "1", "2")
        (group,) = classify_short_addresses(LSVS_1_TO_2, [evidence]).renumbered
        assert (group.ln, group.ln_class, group.slot_a, group.slot_b) == ("CFG/LSVS1", "LSVS", 1, 2)
        assert group.evidence == evidence

    def test_the_privates_may_be_any_iterable_read_once(self):
        """Two LNs each need their evidence; a generator handed in must not
        be spent by the first."""
        rows = [*LGOS_3_TO_5, *LSVS_1_TO_2]
        privates = (d for d in (_goose("CFG/GoSB01", "PUB_1", "3", "5"),
                                _sv("MU_1CFG/LLN0$MS$SVPB01", "1", "2")))
        got = classify_short_addresses(iter(rows), privates)
        assert [g.ln for g in got.renumbered] == ["CFG/LSVS1", "CFG/PUB_1_5LGOS3"]

    def test_one_index_move_cannot_prove_two_lns(self):
        """Two LNs shifting 3 -> 5 beside one subscription going 3 -> 5: the
        SCD would have had both on slot 3, and nothing says which of them the
        subscription supervises. Proving either, by ref order or otherwise,
        is the unproven case passed off as noise."""
        second = [(r.replace("PUB_1_5LGOS3", "PUB_7_5LGOS9"), a, b)
                  for r, a, b in LGOS_3_TO_5]
        got = classify_short_addresses([*LGOS_3_TO_5, *second],
                                       [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.renumbered == ()
        assert len(got.other) == 6

    def test_one_shift_on_an_lgos_and_an_lsvs_is_no_contest(self):
        """Their evidence is of different types, so each has its own."""
        lsvs = [(r.replace("LSVS1", "LSVS3"), a.replace("1", "3"), b.replace("2", "5"))
                for r, a, b in LSVS_1_TO_2]
        got = classify_short_addresses([*LGOS_3_TO_5, *lsvs], [
            _goose("CFG/GoSB01", "PUB_1", "3", "5"),
            _sv("MU_1CFG/LLN0$MS$SVPB01", "3", "5")])
        assert [(g.ln, g.slot_a, g.slot_b) for g in got.renumbered] == [
            ("CFG/LSVS3", 3, 5), ("CFG/PUB_1_5LGOS3", 3, 5)]
        assert got.other == ()

    def test_lgos_rows_are_not_proven_by_an_sv_index(self):
        got = classify_short_addresses(LGOS_3_TO_5, [_sv("MU_1CFG/LLN0$MS$SVPB01", "3", "5")])
        assert got.renumbered == ()

    def test_the_same_shift_on_another_ln_class_is_other(self):
        """Only the two supervision classes are renumbered by a reindex."""
        rows = [("CFG/GOSGGIO3.Ind1.stVal", "db:GNCM3", "db:GNCM5")]
        got = classify_short_addresses(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
        assert got.other == tuple(rows)


class TestInputShapes:
    def test_rows_shaped_like_py61850s_records_are_read(self):
        """What `compare_ied(...).short_addresses` holds: frozen records with
        `.ref`, `.a` and `.b`, not tuples. Unpacking one raised TypeError."""
        control = ("CON/RB1GGIO1.SPCSO02.Oper.ctlVal", "db:RB02:RB01", "db:RB01:RB02")
        unrelated = ("PRO/P1PTOC1.Op.general", "db:51P1T", None)
        rows = [_Difference(*r) for r in (control, *LGOS_3_TO_5, unrelated)]
        got = classify_short_addresses(rows, [_goose("CFG/GoSB01", "PUB_1", "3", "5")])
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
        got = classify_short_addresses([*LGOS_3_TO_5, *LSVS_1_TO_2], privates)
        assert [g.ln for g in got.renumbered] == ["CFG/PUB_1_5LGOS3"]
        assert got.renumbered[0].evidence.identity == ("CFG/GoSB01", "PUB_1")
        assert got.other == tuple(sorted(LSVS_1_TO_2))

    def test_rows_sharing_a_ref_with_an_absent_side_still_sort(self):
        """`None` is "absent on that side" and does not compare with a string;
        two rows of one ref used to crash the sort with a TypeError."""
        rows = [("PRO/A.Op.general", "db:B", None), ("PRO/A.Op.general", None, "db:B")]
        assert classify_short_addresses(rows, []).other == (rows[1], rows[0])
