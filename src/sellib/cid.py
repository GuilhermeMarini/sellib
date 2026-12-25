"""SEL's layer of comparing the CID a relay runs with that IED in the SCD.

The comparison itself is vendor-neutral and is not here: `py61850.scl`
compares one IED in two SCL documents and hands back what differs, leaving
two things alone because they are a vendor's -- the grammar inside `sAddr`,
and `Private` elements. This module is SEL's half of both, plus the two steps
that get from what a relay serves to an SCL document at all. It opens no
socket: the bytes arrive from whoever read them off the relay.

    raw = <SET_61850.CID, read over MMS file services>
    xml = inflate_cid(raw)                       # zlib -> SCL bytes, DTD refused
    path = cid_path(cfg_xml)                     # where /CFG.XML says it is

    short_address(dai_element)                   # handed to py61850's compare
    privates = compare_privates(scd, cid, ied_a="REL_A")
    groups = classify_short_addresses(rows, privates)

Measured on 32 SEL IEDs of one station (2026-12-22, read-only), which is
where every rule below comes from:

- **Where the CID is.** 28 relays serve one, every one named `SET_61850.CID`,
  a raw zlib stream (`78 01`) holding a single-IED SCL of 0.8 to 1.7 MB. It
  is in `/SETTINGS/` on the 487E-5S/-5P, SEL-401 and 411L and at the root on
  the 751, 311C-1, 2440 and 2414, and `/CFG.XML` declares which.
- **Two spellings of one address.** The 311C-1 writes SEL's short address as
  `esel:datasrc` in place of `sAddr`; the values matched 4,107 of 4,107.
- **Short-address differences of two kinds that must not be classed
  together**, 491 rows, all on the six 487E-3:
  remote bits behind 61850 controls (140 rows, the `Oper.ctlVal` pair
  reversed and `stVal` moved to the other bit -- a remap made on site, so
  always a finding), and LGOS slot renumbering (`db:GBFO1` -> `db:GBFO2`,
  the whole LN shifted by the same amount as its subscription's `index`;
  proven for 209 rows, and NOT for another relay's 142 rows that follow the
  pattern with no index change behind them).
"""

from __future__ import annotations

import logging
import re
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import zip_longest
from typing import NamedTuple
from xml.etree import ElementTree as ET

from py61850.scl import SclDocument, reject_dtd_in_bytes

_logger = logging.getLogger(__name__)

#: The namespace SEL Architect writes its own attributes and elements in.
#: Every one of the 345 factory ICDs in the corpus declares it as `esel`.
SEL_NS = "http://www.selinc.com/2006/61850"

_DATASRC = f"{{{SEL_NS}}}datasrc"

#: Ceiling on a CID's XML, inflated. Real ones are 0.8 to 1.7 MB; eight times
#: the largest leaves room for a much bigger relay while still refusing a
#: zlib stream that inflates a thousand-fold, which is what a bomb is.
MAX_CID_BYTES = 16 * 1024 * 1024

#: How deep the walk to SEL's blocks, and the reading of one, may go. A Private
#: block comes from a file off the network, and a recursive reader of an
#: unbounded nesting dies with RecursionError. Measured on the reference SCD
#: and a relay's CID: an IED is 9 levels deep and a SEL block 2.
MAX_NESTING = 64

#: Fields, and receive-list entries, one block may hold. The same measurement:
#: the largest real block has 254 fields (a `SEL_Quality_Processing`), the
#: longest receive list 52 entries.
MAX_BLOCK_FIELDS = 10_000

#: What `/CFG.XML` calls the CID's `SettingClass`, verbatim.
CID_SETTING_CLASS = "IEC 61850 CID"


class CidError(ValueError):
    """The bytes are not a CID this module can read: neither a zlib stream nor
    XML, or a zlib stream that is corrupt or ends early. Also raised by
    `compare_privates` for a document nested deeper than `MAX_NESTING` or a
    block larger than `MAX_BLOCK_FIELDS`, on either side.

    A `ValueError`, so a caller already catching that for a bad file keeps
    catching this. The message is Portuguese: it is shown to whoever is
    commissioning the relay.
    """


class CidTooLarge(CidError):
    """The CID's XML is larger than the cap. See `MAX_CID_BYTES`."""


def _local(tag) -> str:
    """Local name of an element's tag; `""` for a comment or a processing
    instruction, whose `tag` is a factory function rather than a string."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _elements(node: ET.Element) -> list[ET.Element]:
    return [c for c in node if _local(c.tag)]


def _looks_like_xml(data: bytes) -> bool:
    return data.removeprefix(b"\xef\xbb\xbf").lstrip()[:1] == b"<"


def _looks_like_zlib(data: bytes) -> bool:
    """RFC 1950's header: deflate (CM 8), and a check value that makes the
    first two bytes a multiple of 31. `78 01` is what every relay wrote."""
    return (len(data) >= 2 and data[0] & 0x0F == 8
            and ((data[0] << 8) | data[1]) % 31 == 0)


def _too_large(max_bytes: int) -> CidTooLarge:
    return CidTooLarge(f"CID recusado: o XML passa de {max_bytes} bytes "
                       f"(os reais têm menos de 2 MB).")


def inflate_cid(raw: bytes, *, max_bytes: int = MAX_CID_BYTES) -> bytes:
    """The SCL bytes inside a CID as a relay serves it.

    A raw zlib stream is inflated, and XML that is already plain passes
    through unchanged -- a CID copied off a relay by another tool may already
    have been. Anything else raises `CidError`, as does a zlib stream that is
    corrupt or ends before its end marker: half a document is not a CID.

    **The inflated size is capped at `max_bytes`, and the cap is enforced
    while inflating**, not after: the decompressor is asked for one byte more
    than the cap and stops there, so a stream that would inflate to gigabytes
    costs `max_bytes` of memory before `CidTooLarge` is raised. Plain XML is
    held to the same cap, so one rule describes what can come back.

    **A DTD is refused** with `py61850.scl.DtdNotAllowed`, through the one
    copy of that check every SCL reader in this workspace shares. The bytes
    come off a relay over the network, which makes them no more trusted than
    an upload.
    """
    if _looks_like_zlib(raw):
        inflater = zlib.decompressobj()
        try:
            xml = inflater.decompress(raw, max_bytes + 1)
        except zlib.error as e:
            raise CidError(f"CID corrompido: o fluxo zlib não abre ({e}).") from e
        if len(xml) > max_bytes:
            raise _too_large(max_bytes)
        if not inflater.eof:
            raise CidError("CID incompleto: o fluxo zlib termina antes do fim.")
    elif _looks_like_xml(raw):
        if len(raw) > max_bytes:
            raise _too_large(max_bytes)
        xml = raw
    else:
        raise CidError("O arquivo não é um CID: nem zlib nem XML.")
    reject_dtd_in_bytes(xml)
    return xml


def cid_path(cfg_xml: bytes) -> str | None:
    """Where the relay keeps its CID, as `/CFG.XML` declares it.

    `classFilePath + classFilename` of the `SettingClass` whose
    `classLongName` is `IEC 61850 CID`, with SEL's backslashes made forward
    slashes and the result made absolute: `"\\"` gives `/SET_61850.CID` and
    `"\\SETTINGS\\"` gives `/SETTINGS/SET_61850.CID`.

    `None` when there is no such entry, or it names no file, and also when the
    file cannot be read -- malformed, or declaring a DTD, which is refused
    before the parser sees it and logged. All of these leave the caller the
    same fallback, which is to probe `/SETTINGS/` and `/` itself, and a relay
    is never left uncompared because of the file that merely points at its
    CID.
    """
    try:
        reject_dtd_in_bytes(cfg_xml)
        root = ET.fromstring(cfg_xml)
    except ValueError as e:     # DtdNotAllowed is one
        _logger.warning("CFG.XML recusado: %s", e)
        return None
    except ET.ParseError as e:
        _logger.warning("CFG.XML ilegível: %s", e)
        return None
    for entry in root.iter():
        if (_local(entry.tag) != "SettingClass"
                or (entry.get("classLongName") or "").strip() != CID_SETTING_CLASS):
            continue
        filename = (entry.get("classFilename") or "").strip()
        if not filename:
            return None
        folder = (entry.get("classFilePath") or "").strip().replace("\\", "/").strip("/")
        return "/" + (folder + "/" if folder else "") + filename
    return None


def short_address(element: ET.Element) -> str | None:
    """A DAI's SEL short address: `sAddr`, else `esel:datasrc`, else `None`.

    Takes the `DAI` element itself, which is what py61850's vendor-neutral
    compare hands it: that compare reads `sAddr` by default and has no view
    on SEL's other spelling. The 311C-1's CID writes `esel:datasrc` where
    every other relay writes `sAddr`, with the same values -- 4,107 of 4,107
    -- so reading only `sAddr` would report each of them as an address the
    relay dropped.

    An empty `sAddr` counts as none. Only SEL's namespace is read: a
    `datasrc` attribute in another vendor's namespace is not SEL's grammar.
    """
    return element.get("sAddr") or element.get(_DATASRC) or None


# -- SEL's Private blocks, compared ------------------------------------------

#: Verdicts, as py61850's compare words them: a block on both sides that
#: differs, or a block on one side only. `a` is the reference (the SCD), `b`
#: the device file (the CID).
DIFFERENT = "different"
ONLY_A = "only_a"
ONLY_B = "only_b"

#: Only SEL's own blocks are compared. A Siemens block in the same IED -- a
#: mixed-vendor SCD exported by DIGSI carries them -- is siemenslib's.
SEL_PRIVATE_PREFIX = "SEL_"

#: `SEL_IedInfo` children that record the export, not the relay: when
#: Architect sent the CID (present on every relay, absent from every SCD, by
#: construction) and where on the engineer's PC it found the ICD. Comparing
#: them would put a row on every relay that says nothing about it -- the same
#: reason a Header `version` is not a change signal.
IED_INFO_BOOKKEEPING = frozenset({"CidSentTime", "IcdFilePath"})

#: A subscription's fields in the order a reader needs them, ahead of the
#: rest. `index` first because it is what the renumbering proof reads; then
#: what identifies the stream on the wire. pac-ct shows at most eight.
_STREAM_FIELDS_FIRST = ("index", "mAddr", "APPID", "VLAN-ID", "VLAN-PRIORITY",
                        "pubRxStatus")


class FieldDiff(NamedTuple):
    """One field of a block that differs. `None` is "absent on that side"."""
    name: str
    a: str | None
    b: str | None


class EntryDiff(NamedTuple):
    """One position of a subscription's receive list that differs, 1-based.
    The value is the entry's `tdlString`; `None` past the end of a list."""
    position: int
    a: str | None
    b: str | None


@dataclass(frozen=True)
class PrivateDiff:
    """One SEL `Private` block, or one subscription inside one, that differs.

    `location` is where in the IED the block sits, in 61850 reference style
    WITHOUT the IED's name -- `""` for the IED itself, `CFG/LLN0.GoSB10` for a
    `GSEControl` -- so blocks pair up when the two sides name the IED
    differently. `identity` tells apart the several things one block holds:
    `("CFG/GoSB02", "PUB_1")` (control block, publisher) for a GOOSE
    subscription, `(svCbRef,)` for an SV one, `()` for a block that is one
    thing.

    `fields` is every field that differs; on a one-sided row it is every
    field, with the absent side `None`. `entries` is the same for a
    subscription's receive list, compared by position because position is
    the dataset member an entry maps.
    """
    type: str
    location: str
    identity: tuple[str, ...]
    verdict: str
    fields: tuple[FieldDiff, ...] = ()
    entries: tuple[EntryDiff, ...] = ()

    @property
    def ref(self) -> str:
        """`"SEL_GooseSubscription · CFG/GoSB02 · PUB_1"`: type, location and
        identity, the empty parts left out."""
        return " · ".join(p for p in (self.type, self.location, *self.identity) if p)


class _Fields(dict[str, str]):
    """A block's fields, built so that nothing in the block is lost.

    `put` never overwrites. A name already taken gets the numbering repeated
    siblings get -- `VB001`, `VB001[2]`, ... -- so two `QualityProcessing`
    for one address, two `Address` elements, or a generic field that happens
    to spell a keyed one are all still compared. Keeping one of them hid
    whatever the other changed.

    It also enforces `MAX_BLOCK_FIELDS`, and is the one place that does.
    """

    def __init__(self) -> None:
        super().__init__()
        self._next: dict[str, int] = {}

    def put(self, name: str, value: str) -> None:
        if name in self:
            k = self._next.get(name, 2)
            while f"{name}[{k}]" in self:
                k += 1
            self._next[name] = k + 1
            name = f"{name}[{k}]"
        if len(self) >= MAX_BLOCK_FIELDS:
            raise _block_too_large()
        self[name] = value


def _block_too_large() -> CidError:
    return CidError(f"Bloco Private recusado: passa de {MAX_BLOCK_FIELDS} campos "
                    f"(os reais têm algumas centenas).")


def _too_deep() -> CidError:
    return CidError(f"Arquivo recusado: elementos aninhados além de {MAX_NESTING} "
                    f"níveis (um IED real tem 9).")


class _Block(NamedTuple):
    fields: dict[str, str]
    entries: tuple[str, ...] = ()


def _flatten(elements, out: _Fields, prefix: str = "", depth: int = 1) -> _Fields:
    """Any block, generically: one field per element text and per attribute,
    named by the path of local names down to it -- `MMS@inactivityTimeout`,
    `FtpUsername`. A repeated sibling is numbered from its second occurrence
    (`Originator`, `Originator[2]`, ...), so a list that grows by one on a
    side names exactly the element it gained.

    `depth` is the level `elements` sit at below the block; anything below
    `MAX_NESTING` raises `CidError` rather than recursing until Python's own
    stack gives out."""
    if elements and depth > MAX_NESTING:
        raise _too_deep()
    seen: dict[str, int] = {}
    for el in elements:
        name = _local(el.tag)
        seen[name] = seen.get(name, 0) + 1
        label = name if seen[name] == 1 else f"{name}[{seen[name]}]"
        path = f"{prefix}/{label}" if prefix else label
        text = (el.text or "").strip()
        if text:
            out.put(path, text)
        for key, value in el.attrib.items():
            out.put(f"{path}@{_local(key)}", value)
        _flatten(_elements(el), out, path, depth + 1)
    return out


def _subscriptions(children, element: str, entry: str, identify):
    """`{identity: _Block}` for the subscriptions in a subscription block.

    Each subscription is keyed by what `identify` reads off it -- never by
    position, because a reindexed list is exactly what has to pair up. Its
    attributes are its fields, the identifying ones left out; its `entry`
    children are its receive list; anything else inside it is flattened into
    its fields, so nothing in the block goes unread.
    """
    out: dict[tuple[str, ...], _Block] = {}
    rest = []
    for el in children:
        if _local(el.tag) != element:
            rest.append(el)
            continue
        identity, consumed = identify(el, len(out) + 1)
        while identity in out:          # a file that lists one stream twice
            identity = (*identity, f"#{len(out) + 1}")
        fields = _Fields()
        for key, value in el.attrib.items():
            if key not in consumed:
                fields.put(_local(key), value)
        entries: list[str] = []
        others = []
        for child in _elements(el):
            if _local(child.tag) == entry:
                if len(entries) >= MAX_BLOCK_FIELDS:
                    raise _block_too_large()
                entries.append(child.get("tdlString") or "")
            else:
                others.append(child)
        _flatten(others, fields, depth=2)
        out[identity] = _Block(fields, tuple(entries))
    if rest:
        out[()] = _Block(_flatten(rest, _Fields()))
    return out


def _goose_identity(el, position):
    ied = (el.get("iedName") or "").strip()
    ld = (el.get("ldInst") or "").strip()
    cb = (el.get("cbName") or "").strip()
    if ied and cb:
        return (f"{ld}/{cb}", ied), {"iedName", "ldInst", "cbName"}
    if el.get("goCbRef"):
        return (el.get("goCbRef"),), {"goCbRef"}
    return (f"#{position}",), set()


def _sv_identity(el, position):
    for attr in ("svCbRef", "smvID"):
        if el.get(attr):
            return (el.get(attr),), {attr}
    return (f"#{position}",), set()


def _keyed_children(children, element: str, key: str, value: str | None,
                    fields: _Fields, depth: int = 1) -> _Fields:
    """A block that is a list of `element`s, each naming itself in `key`:
    one field per element, named by its key, put into `fields`. `value` is
    the attribute that holds the value, or `None` for the element's text.
    Anything else in the block is flattened generically, after the keyed
    fields, so it can never take a keyed field's name."""
    rest = []
    for el in children:
        name = el.get(key)
        if _local(el.tag) != element or not name:
            rest.append(el)
            continue
        fields.put(name, (el.get(value) if value else (el.text or "").strip()) or "")
    return _flatten(rest, fields, depth=depth)


def _tx_address(children):
    """One field per `P` type, across every `Address` element in the block:
    a second `Address` numbers its fields (`APPID[2]`) rather than
    overwriting the first's."""
    fields = _Fields()
    rest = []
    for el in children:
        if _local(el.tag) == "Address":
            _keyed_children(_elements(el), "P", "type", None, fields, depth=2)
        else:
            rest.append(el)
    return {(): _Block(_flatten(rest, fields))}


#: How each type SEL writes is read. Any SEL type not listed is flattened
#: generically by `_flatten`.
_READERS = {
    "SEL_GooseSubscription": lambda ch: _subscriptions(
        ch, "GooseSubscription", "GooseRxEntry", _goose_identity),
    "SEL_SVSubscription": lambda ch: _subscriptions(
        ch, "SVSubscription", "SVRxEntry", _sv_identity),
    "SEL_GOOSETXAddress": _tx_address,
    "SEL_Quality_Processing": lambda ch: {(): _Block(_keyed_children(
        ch, "QualityProcessing", "address", "value", _Fields()))},
    "SEL_IedInfo": lambda ch: {(): _Block(_flatten(
        [el for el in ch if _local(el.tag) not in IED_INFO_BOOKKEEPING], _Fields()))},
}


def _sel_privates(ied: ET.Element) -> dict[tuple[str, str], list[ET.Element]]:
    """`{(location, type): [Private, ...]}` for every SEL block in one IED.

    Walks the whole IED, because SEL writes blocks below it too (the TX
    address on each `GSEControl`), and never INTO a `Private`: its content
    is its vendor's whatever the tags inside look like. Two blocks of one
    type at one place are read as one. An element deeper than `MAX_NESTING`
    below the IED raises `CidError`; a real IED is 9 levels deep.
    """
    found: dict[tuple[str, str], list[ET.Element]] = {}

    def walk(node, ld, path, depth):
        for child in node:
            name = _local(child.tag)
            if not name:
                continue
            if depth > MAX_NESTING:
                raise _too_deep()
            if name == "Private":
                kind = child.get("type") or ""
                if kind.startswith(SEL_PRIVATE_PREFIX):
                    location = (".".join(path) if ld is None
                                else ld + ("/" + ".".join(path) if path else ""))
                    found.setdefault((location, kind), []).append(child)
            elif name == "LDevice":
                walk(child, child.get("inst") or "", (), depth + 1)
            elif name == "LN0":
                walk(child, ld, (*path, "LLN0"), depth + 1)
            elif name == "LN":
                walk(child, ld, (*path, (child.get("prefix") or "")
                                 + (child.get("lnClass") or "")
                                 + (child.get("inst") or "")), depth + 1)
            else:
                walk(child, ld, (*path, child.get("name") or name), depth + 1)

    walk(ied, None, (), 1)
    return found


def _blocks(ied: ET.Element) -> dict[tuple[str, str, tuple[str, ...]], _Block]:
    out = {}
    for (location, kind), privates in _sel_privates(ied).items():
        children = [c for p in privates for c in _elements(p)]
        reader = _READERS.get(kind)
        if reader is not None:
            blocks = reader(children)
        else:
            fields = _flatten(children, _Fields())
            text = " ".join((p.text or "").strip() for p in privates).strip()
            if text:
                fields.put("#text", text)
            blocks = {(): _Block(fields)}
        for identity, block in blocks.items():
            out[(kind, location, identity)] = block
    return out


def _ied_element(doc: SclDocument, name: str) -> ET.Element:
    ied = doc.ied(name)
    if ied is None:
        raise KeyError(f"o IED {name} não está no documento")
    return ied.element


def _field_diffs(a: dict[str, str], b: dict[str, str], first=()):
    """The fields that differ, `first` ahead of the rest in that order, then
    `a`'s order, then what only `b` has. Linear: the union is a dict, never a
    list searched once per name."""
    names = dict.fromkeys(n for n in first if n in a or n in b)
    names.update(dict.fromkeys(a))
    names.update(dict.fromkeys(b))
    return tuple(FieldDiff(n, a.get(n), b.get(n)) for n in names
                 if a.get(n) != b.get(n))


def compare_privates(a: SclDocument, b: SclDocument, *, ied_a: str,
                     ied_b: str | None = None) -> tuple[PrivateDiff, ...]:
    """Every SEL `Private` block of one IED that differs between two
    `py61850.scl.SclDocument`s, in ref order.

    `a` is the reference (the SCD) and `b` the device file (the CID).
    `ied_b` defaults to `ied_a`; the names differ when a relay runs another
    IED's CID and is compared against the IED that CID names. An IED missing
    from either document raises `KeyError`: an empty answer about an IED that
    is not there would read as "no differences".

    The types SEL writes are read by what they mean:

    - `SEL_GooseSubscription`: one row per subscription, keyed by control
      block and publisher, with `index`, `mAddr`, `APPID`, VLAN and the rest
      as fields and the `GooseRxEntry` list as entries. `index` is the slot
      the subscription occupies, and the evidence
      `classify_short_addresses` reads.
    - `SEL_SVSubscription`: the same, keyed by `svCbRef`, entries
      `SVRxEntry`.
    - `SEL_GOOSETXAddress`: one field per `P` type, at its `GSEControl`.
    - `SEL_Quality_Processing`: one field per address.
    - `SEL_IedInfo`: generically, without `IED_INFO_BOOKKEEPING`.
    - any other SEL type: generically, one field per element text and
      attribute (see `_flatten`).

    A field name two elements share is numbered, never overwritten (see
    `_Fields`). A subscription on one side only is a row even when it holds
    nothing but what identifies it; a block of one thing that holds nothing
    says no more than its absence, and is not.

    The file is not trusted: an element nested deeper than `MAX_NESTING`, or
    a block of more than `MAX_BLOCK_FIELDS` fields or entries, raises
    `CidError`.
    """
    blocks_a = _blocks(_ied_element(a, ied_a))
    blocks_b = _blocks(_ied_element(b, ied_a if ied_b is None else ied_b))
    out = []
    for key in sorted(blocks_a.keys() | blocks_b.keys()):
        kind, location, identity = key
        in_a, in_b = blocks_a.get(key), blocks_b.get(key)
        verdict = ONLY_B if in_a is None else ONLY_A if in_b is None else DIFFERENT
        block_a = in_a or _Block({})
        block_b = in_b or _Block({})
        first = _STREAM_FIELDS_FIRST if kind in ("SEL_GooseSubscription",
                                                 "SEL_SVSubscription") else ()
        fields = _field_diffs(block_a.fields, block_b.fields, first)
        entries = tuple(
            EntryDiff(i, x, y)
            for i, (x, y) in enumerate(zip_longest(block_a.entries, block_b.entries), 1)
            if x != y)
        if not fields and not entries and (verdict == DIFFERENT or not identity):
            # Nothing differs -- or a block of one thing on one side that
            # holds nothing, which says no more than its absence on the
            # other. A subscription is never this: its identity is itself
            # the difference.
            continue
        out.append(PrivateDiff(kind, location, identity, verdict, fields, entries))
    return tuple(out)


# -- short-address differences, classified ------------------------------------

#: A remote bit's name: `RB01`. Whole names only -- `87RB` is the 487E's
#: restrained-differential element, and it is written in the same grammar.
_REMOTE_BIT = re.compile(r"RB\d+")

#: A plain slot address, `db:GBFO3`: a name that does not end in a digit,
#: then the slot. Nothing else -- no `|`, `?` or `:` -- may be in it.
_SLOT_ADDRESS = re.compile(r"db:([A-Za-z0-9_]*[A-Za-z_])(\d+)")

#: The supervision LN classes whose short addresses follow a subscription's
#: slot, and the `Private` type whose `index` is that slot.
_SUPERVISION_EVIDENCE = {"LGOS": "SEL_GooseSubscription",
                         "LSVS": "SEL_SVSubscription"}

#: An LN's name is prefix + class + instance, so its class is the four
#: letters before the trailing instance digits.
_SUPERVISION_LN = re.compile(r".*?(LGOS|LSVS)\d+")

#: One short-address difference: `(ref, a, b)`, `None` where a side has none.
Row = tuple[str, str | None, str | None]


@dataclass(frozen=True)
class RemoteBitChange:
    """A short address that changes which remote bit a 61850 control operates
    or reports. Always a finding.

    `attribute` is `"ctlVal"` for an `Oper.ctlVal` -- what an operate pulses,
    a `db:<on>:<off>` pair -- or `"stVal"` for the status beside it. `bits_a`
    and `bits_b` are the remote bits each side names, in written order.
    """
    ref: str
    a: str
    b: str
    attribute: str
    bits_a: tuple[str, ...]
    bits_b: tuple[str, ...]


@dataclass(frozen=True)
class Renumbering:
    """One supervision LN whose short addresses all moved from one slot to
    another, proven by its subscription's `index` moving the same way.

    `ln` is the LN's reference without the IED name (`CFG/LGOS3`), `rows` its
    `(ref, a, b)` rows in ref order, and `evidence` the subscription row of
    the Private comparison whose `index` went `slot_a` -> `slot_b`.
    """
    ln: str
    ln_class: str
    slot_a: int
    slot_b: int
    rows: tuple[Row, ...]
    evidence: PrivateDiff


@dataclass(frozen=True)
class ShortAddressClasses:
    """The three groups `classify_short_addresses` returns, each in ref order.

    `control` is findings, `renumbered` is noise, and `other` is every row
    nobody explained, as a `(ref, a, b)` tuple whatever shape it came in.
    """
    control: tuple[RemoteBitChange, ...]
    renumbered: tuple[Renumbering, ...]
    other: tuple[Row, ...]


def _remote_bits(address: str | None) -> tuple[str, ...] | None:
    """`db:RB02:RB01` -> `("RB02", "RB01")`; `None` unless every name in the
    address is a remote bit."""
    if not address or not address.startswith("db:"):
        return None
    names = tuple(n.strip().upper()
                  for n in re.split(r"[|:]", address[3:].split("?", 1)[0]))
    if names and all(_REMOTE_BIT.fullmatch(n) for n in names):
        return names
    return None


def _remote_bit_change(ref: str, a: str | None, b: str | None) -> RemoteBitChange | None:
    if ref.endswith(".Oper.ctlVal"):
        attribute = "ctlVal"
    elif ref.endswith(".stVal"):
        attribute = "stVal"
    else:
        return None
    if a is None or b is None:
        return None
    bits_a, bits_b = _remote_bits(a), _remote_bits(b)
    if bits_a is None or bits_b is None:
        return None
    return RemoteBitChange(ref, a, b, attribute, bits_a, bits_b)


def _supervision_ln(ref: str) -> tuple[str, str] | None:
    """`("CFG/PUB_5LGOS3", "LGOS")` for a row under an LGOS or LSVS LN."""
    ld, slash, rest = ref.partition("/")
    ln = rest.split(".", 1)[0]
    if not slash or not ld or "." not in rest:
        return None
    match = _SUPERVISION_LN.fullmatch(ln)
    return (f"{ld}/{ln}", match.group(1)) if match else None


def _shift(rows) -> tuple[int, int] | None:
    """The one slot move every row shares, or `None` if any row is not a plain
    `db:<P><a>` -> `db:<P><b>` with the same `P`, or they disagree."""
    shifts = set()
    for _, a, b in rows:
        ma = _SLOT_ADDRESS.fullmatch(a or "")
        mb = _SLOT_ADDRESS.fullmatch(b or "")
        if ma is None or mb is None or ma.group(1) != mb.group(1):
            return None
        shifts.add((int(ma.group(2)), int(mb.group(2))))
    if len(shifts) != 1:
        return None
    (shift,) = shifts
    return shift if shift[0] != shift[1] else None


def _index_move(diff: PrivateDiff) -> tuple[int, int] | None:
    for f in diff.fields:
        if f.name == "index":
            try:
                return (int(f.a), int(f.b)) if f.a is not None and f.b is not None else None
            except ValueError:
                return None
    return None


def _as_row(row) -> Row:
    """`(ref, a, b)` from a 3-tuple or from a record with `.ref`, `.a` and
    `.b` -- which is what `py61850.scl.compare_ied(...).short_addresses`
    holds, and which this library does not import."""
    if hasattr(row, "ref"):
        return (row.ref, row.a, row.b)
    ref, a, b = row
    return (ref, a, b)


def _row_order(row: Row):
    """Ref order, ties broken by value; `None` (absent) sorts first."""
    ref, a, b = row
    return (ref, a is not None, a or "", b is not None, b or "")


def classify_short_addresses(rows: Iterable, privates: Iterable[PrivateDiff]
                             ) -> ShortAddressClasses:
    """Sort short-address differences into findings, noise and the rest.

    `rows` are the short-address differences py61850's compare returns:
    records with `.ref`, `.a` and `.b`, or plain `(ref, a, b)` tuples, mixed
    if need be. `ref` is in 61850 style without the IED name or an FC
    (`CFG/LGOS3.BufOvflCnt.stVal`), `a`/`b` the address on each side or
    `None` where that side's DAI has none. `privates` is `compare_privates`
    for the same IED and the same two documents. Either may be any iterable,
    and every row comes back as a `(ref, a, b)` tuple.

    **control** -- a row whose two values both name only remote bits, on an
    `Oper.ctlVal` or an `stVal`: it changes what a 61850 operate pulses, or
    which bit the status beside it reads. On the reference station that was
    140 rows on the six 487E-3, remapped on site on purpose. It is a finding
    every time, whatever else is true, and no rule here may turn it into
    noise.

    **renumbered** -- an LGOS or LSVS LN, all at once or not at all. Proven
    only when every row of the LN is `db:<P><a>` -> `db:<P><b>` (same `P`,
    both sides present), every row shares one shift `a -> b` with `a != b`,
    and exactly one subscription of the matching type -- `SEL_GooseSubscription`
    for LGOS, `SEL_SVSubscription` for LSVS -- has an `index` going exactly
    `a -> b`, both sides present. One row off the pattern, or an index on one
    side only, and the whole LN is **other**. The pattern alone is not
    proof: a relay on the reference station has 142 such rows with no index
    change behind them.

    **The evidence is used once.** One index move proves at most one LN. Two
    LNs of one class with the same shift, or two subscriptions with the same
    move, prove nothing, and every LN involved is **other**: the SCD would
    have had two of them on one slot, and nothing here says which one the
    subscription supervises -- taking the first in ref order would be a guess
    passed off as noise.

    **other** -- every row not explained above.
    """
    ordered = sorted((_as_row(r) for r in rows), key=_row_order)
    control = []
    by_ln: dict[tuple[str, str], list[Row]] = {}
    other: list[Row] = []
    for row in ordered:
        change = _remote_bit_change(*row)
        if change is not None:
            control.append(change)
            continue
        supervised = _supervision_ln(row[0])
        if supervised is not None:
            by_ln.setdefault(supervised, []).append(row)
        else:
            other.append(row)

    # Index moves by (Private type, move), and LNs by (class, shift): one
    # pass over each, so neither side of the match is searched per LN.
    evidence: dict[tuple[str, tuple[int, int]], list[PrivateDiff]] = {}
    for diff in privates:
        move = _index_move(diff)
        if move is not None:
            evidence.setdefault((diff.type, move), []).append(diff)
    contenders: dict[tuple[str, tuple[int, int]], list[tuple[str, str]]] = {}
    for key, ln_rows in by_ln.items():
        shift = _shift(ln_rows)
        if shift is None:
            other.extend(ln_rows)
        else:
            contenders.setdefault((key[1], shift), []).append(key)

    renumbered = []
    for (ln_class, shift), lns in contenders.items():
        found = evidence.get((_SUPERVISION_EVIDENCE[ln_class], shift), [])
        if len(found) == 1 and len(lns) == 1:
            ((ln, _),) = lns
            renumbered.append(Renumbering(ln, ln_class, shift[0], shift[1],
                                          tuple(by_ln[lns[0]]), found[0]))
        else:
            for key in lns:
                other.extend(by_ln[key])
    return ShortAddressClasses(tuple(control),
                               tuple(sorted(renumbered, key=lambda r: r.ln)),
                               tuple(sorted(other, key=_row_order)))
