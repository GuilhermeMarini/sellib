"""SEL's `Private` blocks, compared for one IED in two SCL documents.

py61850's vendor-neutral compare leaves `Private` elements alone: they are a
vendor's, and only the vendor knows which of them identify a thing and which
describe it. SEL Architect writes these per IED in the reference station
(32 SEL IEDs): `SEL_IedInfo`, `SEL_IedComm`, `SEL_IedResources`,
`SEL_OriginatorAccess` and `SEL_GooseSubscription` on every one,
`SEL_Quality_Processing` on 28, `SEL_HostFile` on 22, `SEL_SVSubscription` on
6, and `SEL_GOOSETXAddress`/`MinTime`/`MaxTime` on each of 37 `GSEControl`s.

The one that matters most is `SEL_GooseSubscription`: its `index` is the
slot a subscription occupies, and when the list is reindexed every LGOS
short address of that subscription moves with it. That `index` field is the
evidence the renumbering proof reads, so the subscription is keyed by what
it subscribes to -- control block and publisher -- and never by position.

The pair under test is `fixtures/cid_reference.scd` (the SCD side) and
`fixtures/cid_device.cid` (the relay side). Its header comment lists every
difference it holds; each test below pins one.
"""
from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from py61850.scl import SclDocument

import sellib.cid
from sellib.cid import (
    DIFFERENT,
    MAX_BLOCK_BYTES,
    MAX_BLOCK_ELEMENTS,
    MAX_BLOCK_FIELDS,
    MAX_IED_BLOCKS,
    MAX_NESTING,
    MAX_PATH,
    MAX_TOTAL_BYTES,
    ONLY_A,
    ONLY_B,
    CidError,
    EntryDiff,
    FieldDiff,
    PrivateDiff,
    _field_diffs,  # the one helper whose cost is the test
    compare_privates,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _pair() -> tuple[PrivateDiff, ...]:
    scd = SclDocument.parse(FIXTURES / "cid_reference.scd")
    cid = SclDocument.parse(FIXTURES / "cid_device.cid")
    return compare_privates(scd, cid, ied_a="REL_A")


def _by_ref(diffs) -> dict[str, PrivateDiff]:
    return {d.ref: d for d in diffs}


def _doc(ieds: str) -> SclDocument:
    return SclDocument(ET.fromstring(
        '<SCL xmlns="http://www.iec.ch/61850/2003/SCL" '
        'xmlns:esel="http://www.selinc.com/2006/61850">' + ieds + "</SCL>"))


class TestWhatIsFound:
    def test_every_difference_in_the_pair_is_found_in_ref_order_and_nothing_else(self):
        """Absent on purpose: PUB_2's identical subscription, the identical
        `SEL_GOOSETXMinTime`, the `Siemens-IED-Id` (not SEL's), and every
        block of REL_OTHER (not the IED asked for)."""
        assert [(d.ref, d.verdict) for d in _pair()] == [
            ("SEL_GOOSETXAddress · CFG/LLN0.GoSB10", DIFFERENT),
            ("SEL_GooseSubscription · CFG/GoSB01 · PUB_1", DIFFERENT),
            ("SEL_GooseSubscription · CFG/GoSB03 · PUB_3", ONLY_A),
            ("SEL_GooseSubscription · CFG/GoSB04 · PUB_4", ONLY_B),
            ("SEL_HostFile", ONLY_A),
            ("SEL_IedComm", DIFFERENT),
            ("SEL_IedInfo", DIFFERENT),
            ("SEL_Quality_Processing", DIFFERENT),
            ("SEL_SVSubscription · MU_1CFG/LLN0$MS$SVPB01", DIFFERENT),
        ]

    def test_two_documents_that_agree_have_no_private_differences(self):
        scd = SclDocument.parse(FIXTURES / "cid_reference.scd")
        assert compare_privates(scd, scd, ied_a="REL_A") == ()

    def test_the_ied_names_may_differ_and_the_refs_still_line_up(self):
        """A relay running another IED's CID is compared against the IED the
        CID names. No ref carries the IED's own name, so blocks pair up."""
        block = ('<Private type="SEL_IedComm"><esel:MMS inactivityTimeout="900"/>'
                 '</Private>')
        doc = _doc(f'<IED name="REL_X">{block}</IED><IED name="REL_Y">{block}</IED>')
        assert compare_privates(doc, doc, ied_a="REL_X", ied_b="REL_Y") == ()

    def test_ied_b_defaults_to_ied_a(self):
        scd = SclDocument.parse(FIXTURES / "cid_reference.scd")
        cid = SclDocument.parse(FIXTURES / "cid_device.cid")
        assert (compare_privates(scd, cid, ied_a="REL_A")
                == compare_privates(scd, cid, ied_a="REL_A", ied_b="REL_A"))

    def test_an_ied_missing_from_either_document_is_an_error(self):
        """Not an empty answer: "no differences" about an IED that is not
        there would be a false all-clear."""
        scd = SclDocument.parse(FIXTURES / "cid_reference.scd")
        cid = SclDocument.parse(FIXTURES / "cid_device.cid")
        with pytest.raises(KeyError):
            compare_privates(scd, cid, ied_a="REL_OTHER")
        with pytest.raises(KeyError):
            compare_privates(scd, cid, ied_a="REL_A", ied_b="NOPE")

    def test_an_empty_block_and_no_block_say_the_same_thing(self):
        """The reference SCD writes an empty `SEL_GooseSubscription` on an IED
        that subscribes to nothing. Empty against absent is no difference,
        for that type and for any other."""
        a = _doc('<IED name="R"><Private type="SEL_GooseSubscription"/>'
                 '<Private type="SEL_HostFile"/></IED>')
        b = _doc('<IED name="R"/>')
        assert compare_privates(a, b, ied_a="R") == ()
        assert compare_privates(b, a, ied_a="R") == ()

    def test_a_private_inside_a_private_is_not_compared_as_its_own(self):
        """A `Private`'s content is its vendor's, whatever the tags inside it
        look like -- the same rule py61850 holds for a DIGSI `<IED>` decoy."""
        a = _doc('<IED name="R"><Private type="SEL_IedComm"><esel:MMS t="1"/>'
                 '<Private type="SEL_IedInfo"><esel:X>1</esel:X></Private>'
                 '</Private></IED>')
        b = _doc('<IED name="R"><Private type="SEL_IedComm"><esel:MMS t="1"/>'
                 '<Private type="SEL_IedInfo"><esel:X>2</esel:X></Private>'
                 '</Private></IED>')
        assert all(d.type != "SEL_IedInfo" for d in compare_privates(a, b, ied_a="R"))


class TestGooseSubscription:
    def test_a_moved_subscription_carries_its_index_change_and_its_entries(self):
        """Keyed by control block and publisher, so PUB_1 pairs with itself
        although the relay lists it second."""
        d = _by_ref(_pair())["SEL_GooseSubscription · CFG/GoSB01 · PUB_1"]
        assert d.type == "SEL_GooseSubscription"
        assert d.location == ""
        assert d.identity == ("CFG/GoSB01", "PUB_1")
        assert d.fields == (FieldDiff("index", "3", "5"),)
        before = "{Bool,BVstring13,Utctime}"
        after = "{(VB002$r1)Bool,(r1$o0x1807)BVstring13,Utctime}"
        assert d.entries == (EntryDiff(2, before, after,
                                       (FieldDiff("tdlString", before, after),)),)

    def test_a_one_sided_subscription_carries_every_field_index_first(self):
        """pac-ct shows at most eight fields, so the ones that identify the
        stream come first; the absent side is None throughout."""
        d = _by_ref(_pair())["SEL_GooseSubscription · CFG/GoSB04 · PUB_4"]
        assert d.fields == (
            FieldDiff("index", None, "3"),
            FieldDiff("mAddr", None, "01-0C-CD-01-00-04"),
            FieldDiff("APPID", None, "0004"),
            FieldDiff("VLAN-ID", None, "004"),
            FieldDiff("VLAN-PRIORITY", None, "4"),
            FieldDiff("datSet", None, "DS4"),
            FieldDiff("goCbRef", None, "PUB_4CFG/LLN0$GO$GoSB04"),
            FieldDiff("confRev", None, "1"),
        )
        entry = "{(VB020$r0)Bool,(r0$o0x1807)BVstring13,Utctime}"
        assert d.entries == (EntryDiff(1, None, entry, (FieldDiff("tdlString", None, entry),)),)

    def test_a_subscription_only_in_the_scd_has_the_relay_side_none(self):
        d = _by_ref(_pair())["SEL_GooseSubscription · CFG/GoSB03 · PUB_3"]
        assert d.fields[0] == FieldDiff("index", "2", None)
        assert all(f.b is None for f in d.fields)

    @pytest.mark.parametrize("kind, sub", [
        ("SEL_GooseSubscription",
         '<esel:GooseSubscription iedName="PUB_9" ldInst="CFG" cbName="GoSB09"/>'),
        ("SEL_GooseSubscription", '<esel:GooseSubscription goCbRef="PUB_9CFG/LLN0$GO$GoSB09"/>'),
        ("SEL_SVSubscription", '<esel:SVSubscription svCbRef="MU_9CFG/LLN0$MS$SVPB01"/>'),
    ])
    def test_a_bare_subscription_on_one_side_is_still_a_row(self, kind, sub):
        """A subscription that carries nothing but what identifies it has no
        fields left once those are taken for its identity, and no receive
        list. It is still a subscription one side has and the other lacks."""
        a = _doc(f'<IED name="R"><Private type="{kind}">{sub}</Private></IED>')
        b = _doc('<IED name="R"/>')
        (only_a,) = compare_privates(a, b, ied_a="R")
        assert (only_a.verdict, only_a.fields, only_a.entries) == (ONLY_A, (), ())
        (only_b,) = compare_privates(b, a, ied_a="R")
        assert only_b.verdict == ONLY_B

    def test_a_reordered_list_alone_is_not_a_difference(self):
        """PUB_2 is second in the SCD's list and first in the relay's, with
        nothing else changed; position is not identity."""
        assert not any("PUB_2" in d.ref for d in _pair())


class TestSvSubscription:
    def test_an_sv_subscription_is_keyed_by_its_control_block_reference(self):
        d = _by_ref(_pair())["SEL_SVSubscription · MU_1CFG/LLN0$MS$SVPB01"]
        assert d.identity == ("MU_1CFG/LLN0$MS$SVPB01",)
        assert d.fields == (FieldDiff("index", None, "2"),)
        assert d.entries == (EntryDiff(2, "BVstring13", "(IAQ)BVstring13", (
            FieldDiff("tdlString", "BVstring13", "(IAQ)BVstring13"),)),)


class TestTxAddress:
    def test_a_gse_control_s_address_block_is_located_at_its_control_block(self):
        d = _by_ref(_pair())["SEL_GOOSETXAddress · CFG/LLN0.GoSB10"]
        assert d.location == "CFG/LLN0.GoSB10"
        assert d.identity == ()
        assert d.fields == (FieldDiff("APPID", "0010", "0011"),)


class TestIedInfo:
    def test_only_the_class_file_version_differs(self):
        """The relay's copy also carries `CidSentTime` and a different
        `IcdFilePath`. Both are export bookkeeping -- when Architect sent the
        file, and where on the engineer's PC it found the ICD -- and the
        first is present on every relay by construction; reporting them
        would put a row on every relay that says nothing about it."""
        d = _by_ref(_pair())["SEL_IedInfo"]
        assert d.fields == (FieldDiff("ClassFileVersion", "010", "011"),)


class TestQualityProcessing:
    def test_quality_processing_is_compared_per_address(self):
        d = _by_ref(_pair())["SEL_Quality_Processing"]
        assert d.fields == (
            FieldDiff("VB002", "q=0x1807", "q=0x1800"),
            FieldDiff("VB003", None, "q=0x1807"),
        )


class TestAnyOtherType:
    def test_an_element_present_on_one_side_is_a_field(self):
        d = _by_ref(_pair())["SEL_IedComm"]
        assert d.fields == (FieldDiff("FtpUsername", None, "2AC"),)

    def test_a_block_only_in_the_scd_carries_its_text_and_attributes(self):
        d = _by_ref(_pair())["SEL_HostFile"]
        assert {f.name: f.a for f in d.fields} == {
            "host_file": '[LCC]\n\t\t"PROTSEL1",""',
            "host_file@path": "SETTINGS\\",
            "host_file@filename": "SET_LCC.TXT",
            "host_file@allowRemoval": "false",
        }
        assert all(f.b is None for f in d.fields)

    def test_repeated_siblings_are_told_apart_by_position(self):
        """`SEL_OriginatorAccess` is nine `Originator` elements in a row; the
        third one changing must name the third one."""
        def ied(allowed: str) -> str:
            rows = "".join(
                f'<esel:Originator category="{i}" allowed="{allowed if i == 2 else 1}"/>'
                for i in range(4))
            return f'<IED name="R"><Private type="SEL_OriginatorAccess">{rows}</Private></IED>'
        (d,) = compare_privates(_doc(ied("1")), _doc(ied("0")), ied_a="R")
        assert d.fields == (FieldDiff("Originator[3]@allowed", "1", "0"),)


class TestNothingInABlockGoesUnread:
    """Each known type is read by what it means, and an element the reader
    does not expect is flattened into fields rather than dropped: a block
    that changed only where nobody looked must still show."""

    @pytest.mark.parametrize("kind, body", [
        ("SEL_GooseSubscription",
         '<esel:GooseSubscription iedName="P" ldInst="CFG" cbName="G" index="1">'
         '<esel:Extra x="{x}"/></esel:GooseSubscription>'),
        ("SEL_GooseSubscription",
         '<esel:GooseSubscription iedName="P" ldInst="CFG" cbName="G" index="1"/>'
         '<esel:Extra x="{x}"/>'),
        ("SEL_SVSubscription", '<esel:SVSubscription svCbRef="M"/><esel:Extra x="{x}"/>'),
        ("SEL_Quality_Processing",
         '<esel:QualityProcessing address="VB001" value="q"/><esel:Extra x="{x}"/>'),
        ("SEL_GOOSETXAddress", '<esel:Address><esel:P type="APPID">1</esel:P></esel:Address>'
                               '<esel:Extra x="{x}"/>'),
        ("SEL_IedInfo", '<esel:ModelVersionMin>R1</esel:ModelVersionMin><esel:Extra x="{x}"/>'),
    ])
    def test_an_unexpected_element_inside_a_known_block_is_compared(self, kind, body):
        def doc(x):
            return _doc(f'<IED name="R"><Private type="{kind}">'
                        f'{body.format(x=x)}</Private></IED>')
        (d,) = compare_privates(doc("1"), doc("2"), ied_a="R")
        assert d.fields == (FieldDiff("Extra@x", "1", "2"),)

    def test_a_block_holding_only_text_is_compared_by_its_text(self):
        def doc(text):
            return _doc(f'<IED name="R"><Private type="SEL_Note">{text}</Private></IED>')
        (d,) = compare_privates(doc("one"), doc("two"), ied_a="R")
        assert d.fields == (FieldDiff("#text", "one", "two"),)

    def test_a_subscription_naming_no_publisher_is_keyed_by_its_gocbref(self):
        def doc(index):
            return _doc('<IED name="R"><Private type="SEL_GooseSubscription">'
                        '<esel:GooseSubscription goCbRef="PCFG/LLN0$GO$G" '
                        f'index="{index}"/></Private></IED>')
        (d,) = compare_privates(doc("1"), doc("2"), ied_a="R")
        assert d.identity == ("PCFG/LLN0$GO$G",)
        assert d.fields == (FieldDiff("index", "1", "2"),)

    def test_an_sv_subscription_with_no_control_block_reference_is_keyed_by_smvid(self):
        def doc(rate):
            return _doc('<IED name="R"><Private type="SEL_SVSubscription">'
                        f'<esel:SVSubscription smvID="MU_SV" smpRate="{rate}"/>'
                        '</Private></IED>')
        (d,) = compare_privates(doc("4800"), doc("4000"), ied_a="R")
        assert d.identity == ("MU_SV",)

    def test_a_stream_listed_twice_is_kept_twice_rather_than_collapsed(self):
        """Two entries for one control block is a broken file; collapsing them
        would hide the second one's difference behind the first."""
        sub = ('<esel:GooseSubscription iedName="P" ldInst="CFG" cbName="G" '
               'index="{i}"/>')
        a = _doc('<IED name="R"><Private type="SEL_GooseSubscription">'
                 + sub.format(i=1) + sub.format(i=2) + '</Private></IED>')
        b = _doc('<IED name="R"><Private type="SEL_GooseSubscription">'
                 + sub.format(i=3) + sub.format(i=4) + '</Private></IED>')
        diffs = compare_privates(a, b, ied_a="R")
        assert [d.fields for d in diffs] == [(FieldDiff("index", "1", "3"),),
                                             (FieldDiff("index", "2", "4"),)]
        assert all(d.identity[:2] == ("CFG/G", "P") for d in diffs)


def _nested(depth: int, leaf: str) -> str:
    """`depth` levels of `esel:L` around `leaf`."""
    return "<esel:L>" * depth + leaf + "</esel:L>" * depth


class TestLimits:
    """A Private block is whatever the file says it is, and the file came off
    the network. Measured on the reference SCD and a relay's CID: an IED is 9
    levels deep, a SEL block 2, and the largest block has 254 fields (a
    `SEL_Quality_Processing`) and the longest receive list 52 entries. The
    limits are far above that and far below what Python's stack takes."""

    def test_a_block_nested_beyond_the_limit_is_refused_cleanly(self):
        """Deep enough and the walk used to die with RecursionError."""
        for depth in (MAX_NESTING + 1, 5000):
            block = _nested(depth, '<esel:Y v="1"/>')
            doc = _doc(f'<IED name="R"><Private type="SEL_X">{block}</Private></IED>')
            with pytest.raises(CidError):
                compare_privates(doc, doc, ied_a="R")

    def test_a_block_nested_to_the_limit_is_read(self):
        def doc(v):
            block = _nested(MAX_NESTING - 1, '<esel:Y v="' + v + '"/>')
            return _doc(f'<IED name="R"><Private type="SEL_X">{block}</Private></IED>')
        (d,) = compare_privates(doc("1"), doc("2"), ied_a="R")
        assert d.fields[0].name.endswith("/Y@v")

    def test_an_ied_nested_beyond_the_limit_is_refused_cleanly(self):
        """The walk to the blocks goes through every element of the IED."""
        sdis = '<SDI name="s">' * 5000 + "</SDI>" * 5000
        doc = _doc(f'<IED name="R"><AccessPoint name="S1"><Server><LDevice inst="CFG">'
                   f'<LN0 lnClass="LLN0" inst="" lnType="T"><DOI name="d">{sdis}</DOI>'
                   f'</LN0></LDevice></Server></AccessPoint></IED>')
        with pytest.raises(CidError):
            compare_privates(doc, doc, ied_a="R")

    def test_a_block_with_more_fields_than_the_limit_is_refused(self):
        """One element with many attributes: the field limit, apart from the
        element limit."""
        def doc(n):
            attrs = " ".join(f'a{i}="q"' for i in range(n))
            return _doc(f'<IED name="R"><Private type="SEL_X"><esel:E {attrs}/>'
                        f'</Private></IED>')
        assert compare_privates(doc(MAX_BLOCK_FIELDS), doc(MAX_BLOCK_FIELDS), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc(MAX_BLOCK_FIELDS + 1), doc(1), ied_a="R")

    def test_a_receive_list_longer_than_the_limit_is_refused(self):
        """Every entry is an element, so the element limit bounds the list."""
        entries = '<esel:GooseRxEntry tdlString="x"/>' * (MAX_BLOCK_ELEMENTS + 1)
        doc = _doc('<IED name="R"><Private type="SEL_GooseSubscription">'
                   '<esel:GooseSubscription iedName="P" ldInst="CFG" cbName="G">'
                   f'{entries}</esel:GooseSubscription></Private></IED>')
        with pytest.raises(CidError):
            compare_privates(doc, doc, ied_a="R")

    def test_the_union_of_field_names_is_built_without_comparing_every_pair(self):
        """Two blocks with no field in common: the union of their names used
        to be deduplicated by list membership, one string comparison per pair
        -- 2 x 10^8 of them for two blocks at the field limit, which is
        seconds per block, and a file can hold thousands of blocks. Counted
        rather than timed, so the test is not at the mercy of a slow runner."""
        compared = 0

        class Name(str):
            __hash__ = str.__hash__

            def __eq__(self, other):
                nonlocal compared
                compared += 1
                return str.__eq__(self, other)

        n = 2000
        a = {Name(f"A{i}"): "q" for i in range(n)}
        b = {Name(f"B{i}"): "q" for i in range(n)}
        assert len(_field_diffs(a, b)) == 2 * n
        assert compared < n     # list membership makes it about 4 x 10^6


class TestByteLimits:
    """The field and element limits count things, not bytes, and every field
    name carries the whole path down to it. A 16 MiB CID could hold a chain
    of 64 tag names of 128 KB each with 10,000 leaves under it: tens of GB of
    names. So names and paths are refused past `MAX_PATH` BEFORE a longer one
    is built, every block has a byte budget, and so does the whole IED.

    Measured on the reference SCD and a relay's CID: the longest field name
    is 69 characters and the longest path the walk builds 52; a block holds
    at most 11,006 bytes, an IED's blocks 16,350, a block 262 elements, and
    an IED 17 SEL blocks."""

    @staticmethod
    def _text(kind: str, text: str, tag: str = "V") -> str:
        return f'<Private type="{kind}"><esel:{tag}>{text}</esel:{tag}></Private>'

    def test_a_field_name_at_the_path_limit_is_read_and_one_past_it_is_refused(self):
        def doc(n, v):
            return _doc('<IED name="R">' + self._text("SEL_X", v, "a" * n) + "</IED>")
        (d,) = compare_privates(doc(MAX_PATH, "1"), doc(MAX_PATH, "2"), ied_a="R")
        assert len(d.fields[0].name) == MAX_PATH
        with pytest.raises(CidError):
            compare_privates(doc(MAX_PATH + 1, "1"), doc(MAX_PATH + 1, "1"), ied_a="R")

    def test_an_attribute_s_field_name_is_held_to_the_same_limit(self):
        def doc(attr):
            tag = "a" * (MAX_PATH - 2)
            return _doc(f'<IED name="R"><Private type="SEL_X"><esel:{tag} {attr}="1"/>'
                        f'</Private></IED>')
        assert compare_privates(doc("b"), doc("b"), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc("bb"), doc("bb"), ied_a="R")

    def test_a_long_attribute_name_is_refused_before_its_field_name_is_built(self, monkeypatch):
        """The attribute's name alone is past the limit: no field name built
        from it may ever reach `put`, where it would already have cost what
        the limit refuses."""
        longest = 0
        put = sellib.cid._Fields.put

        def spy(self, name, value):
            nonlocal longest
            longest = max(longest, len(name))
            return put(self, name, value)

        monkeypatch.setattr(sellib.cid._Fields, "put", spy)
        doc = _doc(f'<IED name="R"><Private type="SEL_X"><esel:E {"b" * (4 * MAX_PATH)}="1"/>'
                   f'</Private></IED>')
        with pytest.raises(CidError):
            compare_privates(doc, doc, ied_a="R")
        assert longest <= MAX_PATH

    def test_a_subscription_s_identity_is_held_to_the_path_limit(self):
        def doc(n):
            return _doc('<IED name="R"><Private type="SEL_GooseSubscription">'
                        f'<esel:GooseSubscription goCbRef="{"r" * n}"/></Private></IED>')
        assert compare_privates(doc(MAX_PATH), doc(MAX_PATH), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc(MAX_PATH + 1), doc(MAX_PATH + 1), ied_a="R")

    def test_identities_are_charged_to_the_block_s_budget(self):
        """Subscriptions that are nothing but a long `goCbRef`: no field, no
        entry, and still bytes held. 1 MiB of them is the budget exactly."""
        def doc(count):
            subs = "".join(f'<esel:GooseSubscription goCbRef="{i:04d}{"r" * (MAX_PATH - 4)}"/>'
                           for i in range(count))
            return _doc(f'<IED name="R"><Private type="SEL_GooseSubscription">{subs}'
                        f'</Private></IED>')
        count = MAX_BLOCK_BYTES // MAX_PATH
        assert count * MAX_PATH == MAX_BLOCK_BYTES     # the sizes below land on it
        assert compare_privates(doc(count), doc(count), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc(count + 1), doc(count), ied_a="R")

    def test_a_keyed_name_is_held_to_the_same_limit(self):
        def doc(n):
            return _doc('<IED name="R"><Private type="SEL_Quality_Processing">'
                        f'<esel:QualityProcessing address="{"V" * n}" value="q"/>'
                        '</Private></IED>')
        assert compare_privates(doc(MAX_PATH), doc(MAX_PATH), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc(MAX_PATH + 1), doc(MAX_PATH + 1), ied_a="R")

    def test_a_location_at_the_path_limit_is_read_and_one_past_it_is_refused(self):
        """`CFG/LLN0.` is 9 characters; the DOI's name makes up the rest."""
        def doc(n, v):
            return _doc('<IED name="R"><AccessPoint name="S1"><Server><LDevice inst="CFG">'
                        f'<LN0 lnClass="LLN0" inst="" lnType="T"><DOI name="{"d" * n}">'
                        + self._text("SEL_X", v) +
                        '</DOI></LN0></LDevice></Server></AccessPoint></IED>')
        (d,) = compare_privates(doc(MAX_PATH - 9, "1"), doc(MAX_PATH - 9, "2"), ied_a="R")
        assert len(d.location) == MAX_PATH
        with pytest.raises(CidError):
            compare_privates(doc(MAX_PATH - 8, "1"), doc(MAX_PATH - 8, "1"), ied_a="R")

    def test_a_block_at_its_byte_budget_is_read_and_one_byte_past_it_is_refused(self):
        """The budget is the sum of name and value lengths: `V` is one."""
        def doc(size):
            return _doc('<IED name="R">' + self._text("SEL_X", "x" * (size - 1)) + "</IED>")
        assert compare_privates(doc(MAX_BLOCK_BYTES), doc(MAX_BLOCK_BYTES), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc(MAX_BLOCK_BYTES + 1), doc(2), ied_a="R")

    def test_an_ied_at_its_byte_budget_is_read_and_one_byte_past_it_is_refused(self):
        """Every block within its own budget, and the IED's blocks together
        at, then just past, theirs."""
        full, rest = divmod(MAX_TOTAL_BYTES, MAX_BLOCK_BYTES)
        assert full >= 1 and rest + 2 <= MAX_BLOCK_BYTES   # the sizes below fit

        def doc(extra):
            sizes = [MAX_BLOCK_BYTES] * (full - 1) + [MAX_BLOCK_BYTES - 2, 2 + rest + extra]
            assert sum(sizes) == MAX_TOTAL_BYTES + extra
            blocks = "".join(self._text(f"SEL_T{i}", "x" * (n - 1))
                             for i, n in enumerate(sizes))
            return _doc(f'<IED name="R">{blocks}</IED>')
        assert compare_privates(doc(0), doc(0), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc(1), doc(0), ied_a="R")

    def test_every_visited_element_counts_not_only_those_that_make_a_field(self):
        """An empty element makes no field and costs a visit all the same."""
        def doc(n):
            return _doc('<IED name="R"><Private type="SEL_X">' + "<esel:E/>" * n
                        + "</Private></IED>")
        assert compare_privates(doc(MAX_BLOCK_ELEMENTS), doc(MAX_BLOCK_ELEMENTS), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc(MAX_BLOCK_ELEMENTS + 1), doc(1), ied_a="R")

    def test_an_ied_with_more_sel_blocks_than_the_limit_is_refused(self):
        """Another vendor's blocks are not SEL's, and do not count."""
        def doc(n):
            return _doc('<IED name="R">' + '<Private type="SEL_X"/>' * n
                        + '<Private type="Siemens-X"/>' * 5 + "</IED>")
        assert compare_privates(doc(MAX_IED_BLOCKS), doc(MAX_IED_BLOCKS), ied_a="R") == ()
        with pytest.raises(CidError):
            compare_privates(doc(MAX_IED_BLOCKS + 1), doc(1), ied_a="R")

    def test_a_chain_of_long_names_is_refused_before_its_paths_are_built(self, monkeypatch):
        """The attack, scaled down: 60 levels of 100-character names with a
        thousand leaves under them. The old reader built a 6 KB name for each
        leaf; now nothing longer than `MAX_PATH` is ever built."""
        longest = 0
        flatten = sellib.cid._flatten

        def spy(elements, out, prefix="", depth=1):
            nonlocal longest
            longest = max(longest, len(prefix))
            return flatten(elements, out, prefix, depth)

        monkeypatch.setattr(sellib.cid, "_flatten", spy)
        tag = "n" * 100
        body = f"<esel:{tag}>" * 60 + '<esel:x v="1"/>' * 1000 + f"</esel:{tag}>" * 60
        doc = _doc(f'<IED name="R"><Private type="SEL_X">{body}</Private></IED>')
        with pytest.raises(CidError):
            compare_privates(doc, doc, ied_a="R")
        assert longest <= MAX_PATH

    def test_a_chain_of_long_names_above_many_blocks_is_refused_in_the_walk(self):
        """The same chain in the IED, with SEL blocks under it: the walk would
        build the long location once per block. 12 levels, so it is the path
        limit and not the nesting one that refuses it."""
        name = "d" * 100
        sdis = f'<SDI name="{name}">' * 12 + '<Private type="SEL_X"/>' * 500 + "</SDI>" * 12
        doc = _doc('<IED name="R"><AccessPoint name="S1"><Server><LDevice inst="CFG">'
                   f'<LN0 lnClass="LLN0" inst="" lnType="T"><DOI name="d">{sdis}</DOI>'
                   '</LN0></LDevice></Server></AccessPoint></IED>')
        with pytest.raises(CidError):
            compare_privates(doc, doc, ied_a="R")


class TestRepeatedKeys:
    """Two elements naming the same key are two fields, numbered as repeated
    siblings already are (`name`, `name[2]`, ...). Keeping only one of them
    hides whatever the other one changed."""

    def test_two_quality_entries_for_one_address_are_both_compared(self):
        def doc(second):
            return _doc('<IED name="R"><Private type="SEL_Quality_Processing">'
                        '<esel:QualityProcessing address="VB001" value="q=1"/>'
                        f'<esel:QualityProcessing address="VB001" value="{second}"/>'
                        '</Private></IED>')
        (d,) = compare_privates(doc("q=2"), doc("q=3"), ied_a="R")
        assert d.fields == (FieldDiff("VB001[2]", "q=2", "q=3"),)

    def test_a_first_entry_is_not_overwritten_by_a_second_of_the_same_address(self):
        def doc(first):
            return _doc('<IED name="R"><Private type="SEL_Quality_Processing">'
                        f'<esel:QualityProcessing address="VB001" value="{first}"/>'
                        '<esel:QualityProcessing address="VB001" value="q=9"/>'
                        '</Private></IED>')
        (d,) = compare_privates(doc("q=1"), doc("q=2"), ied_a="R")
        assert d.fields == (FieldDiff("VB001", "q=1", "q=2"),)

    def test_two_address_elements_of_a_tx_block_are_both_compared(self):
        def doc(appid):
            return _doc('<IED name="R"><Private type="SEL_GOOSETXAddress">'
                        '<esel:Address><esel:P type="APPID">0001</esel:P></esel:Address>'
                        f'<esel:Address><esel:P type="APPID">{appid}</esel:P></esel:Address>'
                        '</Private></IED>')
        (d,) = compare_privates(doc("0002"), doc("0003"), ied_a="R")
        assert d.fields == (FieldDiff("APPID[2]", "0002", "0003"),)

    def test_a_generic_field_never_overwrites_a_keyed_one(self):
        """An address that happens to spell what the generic reader names an
        attribute: the address's own change must still show."""
        def doc(value):
            return _doc('<IED name="R"><Private type="SEL_Quality_Processing">'
                        f'<esel:QualityProcessing address="Extra@x" value="{value}"/>'
                        '<esel:Extra x="1"/></Private></IED>')
        (d,) = compare_privates(doc("q=1"), doc("q=2"), ied_a="R")
        assert d.fields == (FieldDiff("Extra@x", "q=1", "q=2"),)


def _goose_block(*subs: str) -> str:
    return ('<IED name="R"><Private type="SEL_GooseSubscription">' + "".join(subs)
            + "</Private></IED>")


class TestIdentityIsNotPosition:
    """A subscription with no key of its own, or a second copy of one, is
    numbered -- and the number must count only what it could be confused
    with. Counting every subscription before it made one extra subscription
    listed ahead renumber every later one, so each paired with the wrong
    counterpart or none."""

    @pytest.mark.parametrize("kind, keyless, keyed", [
        ("SEL_GooseSubscription", '<esel:GooseSubscription datSet="{x}"/>',
         '<esel:GooseSubscription goCbRef="G"/>'),
        ("SEL_SVSubscription", '<esel:SVSubscription smpRate="{x}"/>',
         '<esel:SVSubscription svCbRef="M"/>'),
    ])
    def test_a_keyless_subscription_is_numbered_among_keyless_ones_only(self, kind, keyless, keyed):
        def doc(*subs):
            return _doc(f'<IED name="R"><Private type="{kind}">{"".join(subs)}</Private></IED>')
        first, second = keyless.format(x="1"), keyless.format(x="2")
        a = doc(first, second)
        b = doc(keyed, first, keyed.replace('"/>', '2"/>'), second)
        diffs = compare_privates(a, b, ied_a="R")
        assert [d.verdict for d in diffs] == [ONLY_B, ONLY_B], [d.ref for d in diffs]
        assert compare_privates(doc(first, second), doc(keyed, first, second),
                                ied_a="R")[0].identity in (("G",), ("M",))

    def test_a_duplicate_is_numbered_among_copies_of_its_own_identity(self):
        sub = '<esel:GooseSubscription iedName="P" ldInst="CFG" cbName="G" index="{i}"/>'
        other = '<esel:GooseSubscription iedName="Q" ldInst="CFG" cbName="H"/>'
        a = _doc(_goose_block(sub.format(i=1), sub.format(i=2)))
        b = _doc(_goose_block(other, sub.format(i=1), other.replace('"H"', '"K"'),
                              sub.format(i=2)))
        assert [d.ref for d in compare_privates(a, b, ied_a="R")] == [
            "SEL_GooseSubscription · CFG/H · Q",
            "SEL_GooseSubscription · CFG/K · Q",
        ]

    def test_a_key_that_spells_a_number_never_takes_another_s(self):
        """A `goCbRef` of `#1` beside the first keyless subscription: both are
        still read, and each still pairs with its counterpart."""
        def doc(index, *ahead):
            return _doc(_goose_block(*ahead, '<esel:GooseSubscription goCbRef="#1" index="1"/>',
                                     f'<esel:GooseSubscription index="{index}"/>'))
        diffs = compare_privates(doc("2"), doc("3", '<esel:GooseSubscription goCbRef="X"/>'),
                                 ied_a="R")
        assert [(d.identity, d.verdict, d.fields) for d in diffs] == [
            (("#2",), DIFFERENT, (FieldDiff("index", "2", "3"),)),
            (("X",), ONLY_B, ()),
        ]


class TestWholeEntries:
    """A receive-list entry used to be its `tdlString` and nothing else: an
    entry that changed anywhere else compared equal."""

    @staticmethod
    def _doc(entry: str) -> SclDocument:
        return _doc(_goose_block('<esel:GooseSubscription goCbRef="G">'
                                 f'{entry}</esel:GooseSubscription>'))

    def test_an_entry_that_differs_outside_its_tdlString_is_a_difference(self):
        (d,) = compare_privates(self._doc('<esel:GooseRxEntry tdlString="x" q="1"/>'),
                                self._doc('<esel:GooseRxEntry tdlString="x" q="2"/>'),
                                ied_a="R")
        assert d.entries == (EntryDiff(1, "x", "x", (FieldDiff("q", "1", "2"),)),)

    def test_an_element_inside_an_entry_is_compared(self):
        (d,) = compare_privates(
            self._doc('<esel:GooseRxEntry tdlString="x"><esel:M v="1"/></esel:GooseRxEntry>'),
            self._doc('<esel:GooseRxEntry tdlString="x"><esel:M v="2"/></esel:GooseRxEntry>'),
            ied_a="R")
        assert d.entries[0].fields == (FieldDiff("M@v", "1", "2"),)

    def test_an_entry_on_one_side_carries_all_of_itself(self):
        (d,) = compare_privates(self._doc(""),
                                self._doc('<esel:GooseRxEntry tdlString="x" q="1"/>'),
                                ied_a="R")
        assert d.entries == (EntryDiff(1, None, "x", (FieldDiff("tdlString", None, "x"),
                                                      FieldDiff("q", None, "1"))),)


def _commented(xml: str) -> SclDocument:
    """`_doc`, through a parser that keeps comments, as py61850's own does
    since it began to."""
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    return SclDocument(ET.fromstring(
        '<SCL xmlns="http://www.iec.ch/61850/2003/SCL" '
        'xmlns:esel="http://www.selinc.com/2006/61850">' + xml + "</SCL>", parser))


class TestEveryTextIsRead:
    """A Private's own text was compared only for a type nobody reads by
    meaning, and the text after an element -- its tail -- never: in both
    places a change went unseen."""

    @pytest.mark.parametrize("kind, body", [
        ("SEL_GooseSubscription", '<esel:GooseSubscription goCbRef="G"/>'),
        ("SEL_SVSubscription", '<esel:SVSubscription svCbRef="M"/>'),
        ("SEL_GOOSETXAddress", '<esel:Address><esel:P type="APPID">1</esel:P></esel:Address>'),
        ("SEL_Quality_Processing", '<esel:QualityProcessing address="VB001" value="q"/>'),
        ("SEL_IedInfo", "<esel:ModelVersionMin>R1</esel:ModelVersionMin>"),
    ])
    def test_a_private_s_own_text_is_compared_whatever_its_type(self, kind, body):
        def doc(text):
            return _doc(f'<IED name="R"><Private type="{kind}">{text}{body}</Private></IED>')
        (d,) = compare_privates(doc("one"), doc("two"), ied_a="R")
        assert (d.ref, d.fields) == (kind, (FieldDiff("#text", "one", "two"),))

    @pytest.mark.parametrize("kind, body, ref, name", [
        ("SEL_X", "<esel:A/>{t}", "SEL_X", "A#tail"),
        ("SEL_X", "<esel:MMS><esel:A/>{t}</esel:MMS>", "SEL_X", "MMS/A#tail"),
        ("SEL_GooseSubscription", '<esel:GooseSubscription goCbRef="G"/>{t}',
         "SEL_GooseSubscription · G", "#tail"),
        ("SEL_SVSubscription", '<esel:SVSubscription svCbRef="M"/>{t}',
         "SEL_SVSubscription · M", "#tail"),
        ("SEL_Quality_Processing", '<esel:QualityProcessing address="VB001" value="q"/>{t}',
         "SEL_Quality_Processing", "VB001#tail"),
        ("SEL_GOOSETXAddress", '<esel:Address><esel:P type="APPID">1</esel:P>{t}</esel:Address>',
         "SEL_GOOSETXAddress", "APPID#tail"),
        ("SEL_GOOSETXAddress", '<esel:Address><esel:P type="APPID">1</esel:P></esel:Address>{t}',
         "SEL_GOOSETXAddress", "Address#tail"),
        ("SEL_IedInfo", "<esel:CidSentTime>x</esel:CidSentTime>{t}",
         "SEL_IedInfo", "CidSentTime#tail"),
    ])
    def test_the_text_after_an_element_is_compared(self, kind, body, ref, name):
        def doc(t):
            return _doc(f'<IED name="R"><Private type="{kind}">{body.format(t=t)}</Private></IED>')
        (d,) = compare_privates(doc("one"), doc("two"), ied_a="R")
        assert (d.ref, d.fields) == (ref, (FieldDiff(name, "one", "two"),))

    @pytest.mark.parametrize("body, where", [
        ('<esel:GooseSubscription goCbRef="G">{t}</esel:GooseSubscription>', "fields"),
        ('<esel:GooseSubscription goCbRef="G"><esel:GooseRxEntry tdlString="x">{t}'
         "</esel:GooseRxEntry></esel:GooseSubscription>", "entry"),
    ])
    def test_a_subscription_s_and_an_entry_s_own_text_is_compared(self, body, where):
        def doc(t):
            return _doc(_goose_block(body.format(t=t)))
        (d,) = compare_privates(doc("one"), doc("two"), ied_a="R")
        found = d.fields if where == "fields" else d.entries[0].fields
        assert found == (FieldDiff("#text", "one", "two"),)

    def test_the_text_after_an_entry_is_the_entry_s(self):
        def doc(t):
            return _doc(_goose_block('<esel:GooseSubscription goCbRef="G">'
                                     f'<esel:GooseRxEntry tdlString="x"/>{t}'
                                     '</esel:GooseSubscription>'))
        (d,) = compare_privates(doc("one"), doc("two"), ied_a="R")
        assert d.entries == (EntryDiff(1, "x", "x", (FieldDiff("#tail", "one", "two"),)),)

    def test_text_where_it_sits_is_compared_and_not_only_its_characters(self):
        """The same characters before an element and after it are two texts."""
        def doc(body):
            return _doc(f'<IED name="R"><Private type="SEL_X"><esel:M>{body}</esel:M>'
                        f'</Private></IED>')
        (d,) = compare_privates(doc("x<esel:A/>"), doc("<esel:A/>x"), ied_a="R")
        assert d.fields == (FieldDiff("M", "x", None), FieldDiff("M/A#tail", None, "x"))

    def test_a_comment_does_not_cut_a_text_short(self):
        """py61850's parser keeps comments, and text after one is the
        comment's tail: reading only `text` read `1` out of `1<!-- -->0`."""
        def doc(value):
            return _commented(f'<IED name="R"><Private type="SEL_X"><esel:V>{value}</esel:V>'
                              f'</Private></IED>')
        (d,) = compare_privates(doc("1<!-- a note -->0"), doc("1"), ied_a="R")
        assert d.fields == (FieldDiff("V", "10", "1"),)
        assert compare_privates(doc("1<!-- a note -->0"), doc("10"), ied_a="R") == ()

    @pytest.mark.parametrize("kind, body, name", [
        ("SEL_Quality_Processing", '<esel:QualityProcessing address="VB001" value="q" note="{x}"/>',
         "VB001@note"),
        ("SEL_Quality_Processing", '<esel:QualityProcessing address="VB001" value="q">{x}'
                                   "</esel:QualityProcessing>", "VB001#text"),
        ("SEL_Quality_Processing", '<esel:QualityProcessing address="VB001" value="q">'
                                   '<esel:M v="{x}"/></esel:QualityProcessing>', "VB001/M@v"),
        ("SEL_GOOSETXAddress", '<esel:Address><esel:P type="APPID" unit="{x}">1</esel:P>'
                               "</esel:Address>", "APPID@unit"),
        ("SEL_GOOSETXAddress", '<esel:Address kind="{x}"><esel:P type="APPID">1</esel:P>'
                               "</esel:Address>", "Address@kind"),
    ])
    def test_everything_in_a_keyed_element_is_compared_not_only_its_value(self, kind, body, name):
        def doc(x):
            return _doc(f'<IED name="R"><Private type="{kind}">{body.format(x=x)}</Private></IED>')
        (d,) = compare_privates(doc("1"), doc("2"), ied_a="R")
        assert d.fields == (FieldDiff(name, "1", "2"),)


class TestLocationIsAReference:
    """A location is where in the IED a block sits, in 61850 reference style.
    An access point's name and its `Server` are not part of a reference, and
    carrying them made blocks above any LDevice fail to pair when two files
    named the access point differently."""

    @pytest.mark.parametrize("where", ["<Server>{}</Server>", "{}"])
    def test_a_block_above_any_ldevice_pairs_across_access_point_names(self, where):
        def doc(ap, v):
            block = f'<Private type="SEL_X"><esel:V>{v}</esel:V></Private>'
            return _doc(f'<IED name="R"><AccessPoint name="{ap}">{where.format(block)}'
                        f"</AccessPoint></IED>")
        (d,) = compare_privates(doc("S1", "1"), doc("P1", "2"), ied_a="R")
        assert (d.verdict, d.location, d.fields) == (DIFFERENT, "",
                                                     (FieldDiff("V", "1", "2"),))
