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
    groups = classify_short_addresses(rows, privates, scd, cid, ied_a="REL_A")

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

#: Fields one block, or one subscription in it, may hold. The same
#: measurement: the largest real block has 254 (a `SEL_Quality_Processing`).
MAX_BLOCK_FIELDS = 10_000

#: The limits above count things, and a field's name carries the whole path
#: down to it, so they alone let a 16 MiB CID ask for tens of GB: 64 nested
#: tag names of 128 KB each, with 10,000 leaves under them. These count bytes
#: and visits. The same measurement, on the reference SCD and a relay's CID:
#:
#: - a field name, a key or a location: at most 69 characters (the walk's
#:   longest path anywhere in an IED is 52). Refused past `MAX_PATH` before a
#:   longer one is ever built.
#: - a block, as the sum of its field names, values, receive-list entries and
#:   identity: at most 11,006 bytes; all of one IED's blocks: 16,350.
#: - a block: at most 262 elements, every visited one counted, not only those
#:   that make a field (the longest receive list is 52 of them).
#: - an IED: at most 17 SEL blocks.
#:
#: The renumbering proof reads a supervision LN under the same limits, the
#: LN in place of a block: at most 115 elements, 4 levels deep, 40 addressed
#: DAIs and a 39-character ref, measured on the 125 LGOS/LSVS of the SCD.
MAX_PATH = 1024
MAX_BLOCK_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024
MAX_BLOCK_ELEMENTS = 10_000
MAX_IED_BLOCKS = 1000

#: What `/CFG.XML` calls the CID's `SettingClass`, verbatim.
CID_SETTING_CLASS = "IEC 61850 CID"


class CidError(ValueError):
    """The bytes are not a CID this module can read: neither a zlib stream nor
    XML, or a zlib stream that is corrupt or ends early. Also raised by
    `compare_privates`, on either side, and by `classify_short_addresses`
    reading an LN, for a document past any of the limits above:
    `MAX_NESTING`, `MAX_PATH`, `MAX_BLOCK_FIELDS`, `MAX_BLOCK_BYTES`,
    `MAX_TOTAL_BYTES`, `MAX_BLOCK_ELEMENTS` or `MAX_IED_BLOCKS`.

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

    The entry is compared whole -- every attribute, its text, the elements
    inside it and the text after it -- and `fields` is every part of it that
    differs, named as a block's fields are with the entry as the root
    (`tdlString`, `M@v`, `#tail`). `a` and `b` are its `tdlString`, what a
    person reads an entry by: `""` for an entry without one, `None` past the
    end of a list.
    """
    position: int
    a: str | None
    b: str | None
    fields: tuple[FieldDiff, ...] = ()


@dataclass(frozen=True)
class PrivateDiff:
    """One SEL `Private` block, or one subscription inside one, that differs.

    `location` is where in the IED the block sits, in 61850 reference style
    WITHOUT the IED's name -- `""` for the IED itself, `CFG/LLN0.GoSB10` for a
    `GSEControl` -- so blocks pair up when the two sides name the IED
    differently. An access point's name and its `Server` are no part of a
    reference and are left out too: a block above any LDevice is at `""`.
    `identity` tells apart the several things one block holds:
    `("CFG/GoSB02", "PUB_1")` (control block, publisher) for a GOOSE
    subscription, `(svCbRef,)` for an SV one, `()` for a block that is one
    thing. One with no key of its own is `("#1",)`, `("#2",)`, ... counted
    among those only, and a second copy of a keyed one gets `"#2"` after its
    key, counted among copies of that key: never a number that a
    subscription listed ahead of it could shift.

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


class _Budget:
    """What reading the SEL blocks of one IED, in one document, may cost.

    One per side of a comparison. `start_block` opens a block -- the children
    of the `Private`s at one place and of one type -- counting every element
    in it before any is read; `spend` charges the bytes a field, an entry or
    an identity holds against the block and against the whole IED. The
    renumbering proof reads an LN under the same limits, one `_Budget("LN")`
    per LN: `what` only names the thing refused.
    """

    __slots__ = ("block", "total", "what")

    def __init__(self, what: str = "Bloco Private") -> None:
        self.block = 0
        self.total = 0
        self.what = what

    def start_block(self, privates: list[ET.Element]) -> None:
        self.block = 0
        visited = 0
        for private in privates:
            for _ in private.iter():
                visited += 1
                if visited - len(privates) > MAX_BLOCK_ELEMENTS:
                    raise _refused(f"{self.what} recusado: passa de "
                                   f"{MAX_BLOCK_ELEMENTS} elementos")

    def spend(self, size: int) -> None:
        self.block += size
        self.total += size
        if self.block > MAX_BLOCK_BYTES:
            raise _refused(f"{self.what} recusado: passa de {MAX_BLOCK_BYTES} bytes")
        if self.total > MAX_TOTAL_BYTES:
            raise _refused(f"IED recusado: seus blocos Private passam de "
                           f"{MAX_TOTAL_BYTES} bytes")


class _Fields(dict[str, str]):
    """A block's fields, built so that nothing in the block is lost.

    `put` never overwrites. A name already taken gets the numbering repeated
    siblings get -- `VB001`, `VB001[2]`, ... -- so two `QualityProcessing`
    for one address, two `Address` elements, or a generic field that happens
    to spell a keyed one are all still compared. Keeping one of them hid
    whatever the other changed.

    It is also where a field's cost is charged: a name past `MAX_PATH`, more
    than `MAX_BLOCK_FIELDS` fields, or bytes past the budget are refused.
    """

    def __init__(self, budget: _Budget) -> None:
        super().__init__()
        self._next: dict[str, int] = {}
        self._budget = budget

    def put(self, name: str, value: str) -> str:
        """Add the field; returns the name it was given."""
        if len(name) > MAX_PATH:
            raise _too_long()
        if name in self:
            k = self._next.get(name, 2)
            while f"{name}[{k}]" in self:
                k += 1
            self._next[name] = k + 1
            name = f"{name}[{k}]"
        if len(self) >= MAX_BLOCK_FIELDS:
            raise _refused(f"Bloco Private recusado: passa de {MAX_BLOCK_FIELDS} campos")
        self._budget.spend(len(name) + len(value))
        self[name] = value
        return name


def _refused(message: str) -> CidError:
    return CidError(message + " (os limites ficam muito acima dos arquivos reais).")


def _too_long() -> CidError:
    return _refused(f"Arquivo recusado: um nome ou caminho passa de {MAX_PATH} caracteres")


def _too_deep() -> CidError:
    return CidError(f"Arquivo recusado: elementos aninhados além de {MAX_NESTING} "
                    f"níveis (um IED real tem 9).")


class _Block(NamedTuple):
    fields: _Fields
    entries: tuple[_Fields, ...] = ()


def _children(containers) -> tuple[str, list[tuple[ET.Element, str]]]:
    """The text of `containers` read as one, split where their element
    children sit: the text before the first child, and each child paired
    with the text after it -- its tail.

    A comment or a processing instruction is not content, and the text on
    either side of one is one text, as it is to a parser that drops them:
    py61850's keeps comments, and the text after one is the comment's
    `tail`, which reading only `text` cut short. Each text is stripped, as
    an element's text always was here: the whitespace between elements is
    the file's layout.
    """
    lead: list[str] = []
    out: list[tuple[ET.Element, list[str]]] = []
    run = lead
    for container in containers:
        run.append(container.text or "")
        for child in container:
            if _local(child.tag):
                run = []
                out.append((child, run))
            run.append(child.tail or "")
    return "".join(lead).strip(), [(el, "".join(t).strip()) for el, t in out]


def _named(path: str, sep: str, name: str) -> str:
    """`path` + `sep` + `name`, or `name` alone at the root; refused past
    `MAX_PATH` before it is built."""
    if (len(path) + len(sep) if path else 0) + len(name) > MAX_PATH:
        raise _too_long()
    return f"{path}{sep}{name}" if path else name


def _suffixed(name: str, suffix: str) -> str:
    if len(name) + len(suffix) > MAX_PATH:
        raise _too_long()
    return name + suffix


def _flatten(children, out: _Fields, prefix: str = "", depth: int = 1) -> _Fields:
    """Any block, generically: one field per text and per attribute, named by
    the path of local names down to it -- `MMS@inactivityTimeout`,
    `FtpUsername`. A repeated sibling is numbered from its second occurrence
    (`Originator`, `Originator[2]`, ...), so a list that grows by one on a
    side names exactly the element it gained. `children` are `(element,
    tail)` pairs, as `_children` makes them, and the text after an element
    is a field of its own, `<its path>#tail`: the same characters before an
    element and after it are two different texts.

    `depth` is the level the elements sit at below the block; anything below
    `MAX_NESTING` raises `CidError` rather than recursing until Python's own
    stack gives out."""
    if children and depth > MAX_NESTING:
        raise _too_deep()
    seen: dict[str, int] = {}
    for el, tail in children:
        name = _local(el.tag)
        seen[name] = seen.get(name, 0) + 1
        # Measured before the name is built, never after: building it is the
        # cost the limit is there to refuse.
        path = _named(prefix, "/", name if seen[name] == 1 else f"{name}[{seen[name]}]")
        text, inner = _children([el])
        if text:
            out.put(path, text)
        for key, value in el.attrib.items():
            out.put(_named(path, "@", _local(key)), value)
        _flatten(inner, out, path, depth + 1)
        if tail:
            out.put(_suffixed(path, "#tail"), tail)
    return out


def _record(el: ET.Element, tail: str, out: _Fields, depth: int,
            skip=frozenset(), take=None) -> list[tuple[ET.Element, str]]:
    """`el` read whole into `out` as the root of its own fields, which is how
    a subscription and a receive-list entry are read: its attributes by
    their own names, `skip` left out; its text as `#text`; its element
    children flattened; and `tail`, the text after it, as `#tail`. The
    children `take` accepts are not read here but returned, with their
    tails, for the caller."""
    for key, value in el.attrib.items():
        if key not in skip:
            out.put(_local(key), value)
    text, children = _children([el])
    if text:
        out.put("#text", text)
    taken: list[tuple[ET.Element, str]] = []
    rest: list[tuple[ET.Element, str]] = []
    for child in children:
        (taken if take is not None and take(child[0]) else rest).append(child)
    _flatten(rest, out, depth=depth + 1)
    if tail:
        out.put("#tail", tail)
    return taken


def _numbered(identity: tuple[str, ...], seen: dict, taken) -> tuple[str, ...]:
    """`identity` as the n-th of its own kind: a keyless subscription is
    `("#n",)`, counted among keyless ones, and a later copy of a keyed one
    is `(*identity, "#n")`, counted among copies of that identity -- never
    an identity `taken` already holds, which a key spelling `#1` could
    otherwise claim."""
    while True:
        n = seen[identity] = seen.get(identity, 0) + 1
        named = (f"#{n}",) if not identity else identity if n == 1 else (*identity, f"#{n}")
        if named not in taken:
            return named


def _subscriptions(children, budget: _Budget, element: str, entry: str, identify):
    """`{identity: _Block}` for the subscriptions in a subscription block.

    Each subscription is keyed by what `identify` reads off it -- never by
    position, because a reindexed list is exactly what has to pair up (see
    `_numbered` for one with no key, or listed twice). It is read whole by
    `_record`, the identifying attributes left out, with its `entry`
    children as its receive list, each of them read whole too. Anything in
    the block that is no subscription is flattened into the block's own
    fields, so nothing in the block goes unread.
    """
    out: dict[tuple[str, ...], _Block] = {}
    seen: dict[tuple[str, ...], int] = {}
    rest = []
    for el, tail in children:
        if _local(el.tag) != element:
            rest.append((el, tail))
            continue
        identity, consumed = identify(el)
        if any(len(part) > MAX_PATH for part in identity):
            raise _too_long()
        budget.spend(sum(map(len, identity)))
        identity = _numbered(identity, seen, out)
        fields = _Fields(budget)
        listed = _record(el, tail, fields, 1, consumed,
                         lambda child: _local(child.tag) == entry)
        entries = []
        for item, after in listed:
            # Their number is bounded by MAX_BLOCK_ELEMENTS: each is one.
            entries.append(_Fields(budget))
            _record(item, after, entries[-1], 2)
        out[identity] = _Block(fields, tuple(entries))
    if rest:
        out[()] = _Block(_flatten(rest, _Fields(budget)))
    return out


def _goose_identity(el):
    ied = (el.get("iedName") or "").strip()
    ld = (el.get("ldInst") or "").strip()
    cb = (el.get("cbName") or "").strip()
    if ied and cb:
        return (f"{ld}/{cb}", ied), {"iedName", "ldInst", "cbName"}
    if el.get("goCbRef"):
        return (el.get("goCbRef"),), {"goCbRef"}
    return (), set()


def _sv_identity(el):
    for attr in ("svCbRef", "smvID"):
        if el.get(attr):
            return (el.get(attr),), {attr}
    return (), set()


def _keyed_children(children, element: str, key: str, value: str | None,
                    fields: _Fields, depth: int = 1) -> _Fields:
    """A block that is a list of `element`s, each naming itself in `key`:
    one field per element, named by its key, put into `fields`. `value` is
    the attribute that holds the value, or `None` for the element's text.

    Anything else in the block is flattened generically, after the keyed
    fields, so it can never take a keyed field's name. Then the rest of
    each keyed element, under the name its value was given -- its other
    attributes (`VB001@note`), its text when the value is an attribute
    (`VB001#text`), the elements inside it, and the text after it
    (`VB001#tail`): a keyed element is more than its value only in a file
    that changed where nobody looked."""
    rest, keyed = [], []
    for el, tail in children:
        name = el.get(key)
        if _local(el.tag) != element or not name:
            rest.append((el, tail))
            continue
        text, inner = _children([el])
        given = fields.put(name, (el.get(value) if value else text) or "")
        keyed.append((el, tail, given, text, inner))
    _flatten(rest, fields, depth=depth)
    for el, tail, given, text, inner in keyed:
        for attribute, v in el.attrib.items():
            if attribute not in (key, value):
                fields.put(_named(given, "@", _local(attribute)), v)
        if value and text:
            fields.put(_suffixed(given, "#text"), text)
        _flatten(inner, fields, given, depth + 1)
        if tail:
            fields.put(_suffixed(given, "#tail"), tail)
    return fields


def _tx_address(children, budget: _Budget):
    """One field per `P` type, across every `Address` element in the block:
    a second `Address` numbers its fields (`APPID[2]`) rather than
    overwriting the first's. An `Address`'s own attributes, text and tail
    are its fields as a repeated sibling's are: `Address@x`,
    `Address[2]#tail`."""
    fields = _Fields(budget)
    rest = []
    count = 0
    for el, tail in children:
        if _local(el.tag) != "Address":
            rest.append((el, tail))
            continue
        count += 1
        name = "Address" if count == 1 else f"Address[{count}]"
        text, inner = _children([el])
        _keyed_children(inner, "P", "type", None, fields, depth=2)
        for key, value in el.attrib.items():
            fields.put(_named(name, "@", _local(key)), value)
        if text:
            fields.put(name, text)
        if tail:
            fields.put(name + "#tail", tail)
    return {(): _Block(_flatten(rest, fields))}


def _ied_info(children, budget: _Budget):
    """Generically, without `IED_INFO_BOOKKEEPING`. The text after a
    bookkeeping element is the block's, not the export's, and stays."""
    fields = _Fields(budget)
    kept, after = [], []
    for el, tail in children:
        if _local(el.tag) in IED_INFO_BOOKKEEPING:
            if tail:
                after.append((_local(el.tag) + "#tail", tail))
        else:
            kept.append((el, tail))
    _flatten(kept, fields)
    for name, tail in after:
        fields.put(name, tail)
    return {(): _Block(fields)}


#: How each type SEL writes is read. Any SEL type not listed is flattened
#: generically by `_flatten`.
_READERS = {
    "SEL_GooseSubscription": lambda ch, budget: _subscriptions(
        ch, budget, "GooseSubscription", "GooseRxEntry", _goose_identity),
    "SEL_SVSubscription": lambda ch, budget: _subscriptions(
        ch, budget, "SVSubscription", "SVRxEntry", _sv_identity),
    "SEL_GOOSETXAddress": _tx_address,
    "SEL_Quality_Processing": lambda ch, budget: {(): _Block(_keyed_children(
        ch, "QualityProcessing", "address", "value", _Fields(budget)))},
    "SEL_IedInfo": _ied_info,
}


def _generic(children, budget: _Budget):
    return {(): _Block(_flatten(children, _Fields(budget)))}


def _sel_privates(ied: ET.Element) -> dict[tuple[str, str], list[ET.Element]]:
    """`{(location, type): [Private, ...]}` for every SEL block in one IED.

    Walks the whole IED, because SEL writes blocks below it too (the TX
    address on each `GSEControl`), and never INTO a `Private`: its content
    is its vendor's whatever the tags inside look like. Two blocks of one
    type at one place are read as one. The location is a 61850 reference's
    shape, so an `AccessPoint`'s name and its `Server` add nothing to it.

    The IED comes from a file off the network too: an element deeper than
    `MAX_NESTING` (a real IED is 9 levels deep), a location longer than
    `MAX_PATH` -- measured before it is built, at every element the walk
    passes, not only where a block sits -- or more than `MAX_IED_BLOCKS` SEL
    blocks raise `CidError`.
    """
    found: dict[tuple[str, str], list[ET.Element]] = {}
    count = 0

    def walk(node, ld, path, size, depth):
        # `size` is the length the location `ld` + `path` would have; it is
        # kept alongside so a child's is known before its path is built.
        nonlocal count
        for child in node:
            name = _local(child.tag)
            if not name:
                continue
            if depth > MAX_NESTING:
                raise _too_deep()
            if name == "Private":
                kind = child.get("type") or ""
                if kind.startswith(SEL_PRIVATE_PREFIX):
                    count += 1
                    if count > MAX_IED_BLOCKS:
                        raise _refused(f"IED recusado: passa de {MAX_IED_BLOCKS} "
                                       f"blocos Private da SEL")
                    location = (".".join(path) if ld is None
                                else ld + ("/" + ".".join(path) if path else ""))
                    found.setdefault((location, kind), []).append(child)
                continue
            if name in ("AccessPoint", "Server"):
                # No part of a reference: two files that name the access
                # point differently still hold their blocks at one place.
                walk(child, ld, path, size, depth + 1)
                continue
            if name == "LDevice":
                inst = child.get("inst") or ""
                if len(inst) > MAX_PATH:
                    raise _too_long()
                walk(child, inst, (), len(inst), depth + 1)
                continue
            if name == "LN0":
                pieces: tuple[str, ...] = ("LLN0",)
            elif name == "LN":
                pieces = (child.get("prefix") or "", child.get("lnClass") or "",
                          child.get("inst") or "")
            else:
                pieces = (child.get("name") or name,)
            grown = size + (1 if path or ld is not None else 0) + sum(map(len, pieces))
            if grown > MAX_PATH:
                raise _too_long()
            walk(child, ld, (*path, "".join(pieces)), grown, depth + 1)

    walk(ied, None, (), 0, 1)
    return found


def _blocks(ied: ET.Element) -> dict[tuple[str, str, tuple[str, ...]], _Block]:
    out = {}
    budget = _Budget()
    for (location, kind), privates in _sel_privates(ied).items():
        budget.start_block(privates)
        text, children = _children(privates)
        blocks = _READERS.get(kind, _generic)(children, budget)
        if text:
            # The Private's own text, whatever reads the rest of it.
            if () not in blocks:
                blocks[()] = _Block(_Fields(budget))
            blocks[()].fields.put("#text", text)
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


_NO_BLOCK = _Block(_Fields(_Budget()))


def _tdl(entry: dict[str, str] | None) -> str | None:
    return None if entry is None else entry.get("tdlString", "")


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
      as fields and the `GooseRxEntry` list as entries, each compared whole.
      `index` is the slot the subscription occupies, and the evidence
      `classify_short_addresses` reads.
    - `SEL_SVSubscription`: the same, keyed by `svCbRef`, entries
      `SVRxEntry`.
    - `SEL_GOOSETXAddress`: one field per `P` type, at its `GSEControl`.
    - `SEL_Quality_Processing`: one field per address.
    - `SEL_IedInfo`: generically, without `IED_INFO_BOOKKEEPING`.
    - any other SEL type: generically, one field per element text and
      attribute (see `_flatten`).

    Reading a type by meaning never drops the rest of it. Every text is
    compared, whatever the type: the `Private`'s own (`#text`), every
    element's, and the text after an element, `<its path>#tail`. So is
    everything inside a keyed element beside its value (`VB001@note`), and
    whatever in a block its reader does not expect, flattened. A field name
    two elements share is numbered, never overwritten (see `_Fields`). A
    subscription on one side only is a row even when it holds nothing but
    what identifies it; a block of one thing that holds nothing says no
    more than its absence, and is not.

    The file is not trusted: past `MAX_NESTING`, `MAX_PATH`,
    `MAX_BLOCK_FIELDS`, `MAX_BLOCK_BYTES`, `MAX_TOTAL_BYTES`,
    `MAX_BLOCK_ELEMENTS` or `MAX_IED_BLOCKS` it raises `CidError`.
    """
    blocks_a = _blocks(_ied_element(a, ied_a))
    blocks_b = _blocks(_ied_element(b, ied_a if ied_b is None else ied_b))
    out = []
    for key in sorted(blocks_a.keys() | blocks_b.keys()):
        kind, location, identity = key
        in_a, in_b = blocks_a.get(key), blocks_b.get(key)
        verdict = ONLY_B if in_a is None else ONLY_A if in_b is None else DIFFERENT
        block_a = in_a or _NO_BLOCK
        block_b = in_b or _NO_BLOCK
        first = _STREAM_FIELDS_FIRST if kind in ("SEL_GooseSubscription",
                                                 "SEL_SVSubscription") else ()
        fields = _field_diffs(block_a.fields, block_b.fields, first)
        entries = tuple(
            EntryDiff(i, _tdl(x), _tdl(y), _field_diffs(x or {}, y or {}, ("tdlString",)))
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
    or reports -- onto one, off one, or from one to another. Always a
    finding.

    `attribute` is `"ctlVal"` for an `Oper.ctlVal` -- what an operate pulses,
    a `db:<on>:<off>` pair -- or `"stVal"` for the status beside it. `a` and
    `b` are the two addresses, `None` where a side has none, and `bits_a` and
    `bits_b` the remote bits each names, in written order: `()` for a side
    that names none.
    """
    ref: str
    a: str | None
    b: str | None
    attribute: str
    bits_a: tuple[str, ...]
    bits_b: tuple[str, ...]


@dataclass(frozen=True)
class Renumbering:
    """One supervision LN whose short addresses all moved from one slot to
    another -- every addressed `SDI`/`DAI` of it, read from both documents --
    proven by its subscription's `index` moving the same way.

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


def _remote_bits(address: str | None) -> tuple[str, ...]:
    """The remote bits an address names, in written order, upper-cased:
    `db:RB02:RB01` -> `("RB02", "RB01")`, `db:VB001` -> `()`. The prefix and
    the names are read in any case, both of them."""
    if not address or address[:3].lower() != "db:":
        return ()
    names = (n.strip().upper() for n in re.split(r"[|:]", address[3:].split("?", 1)[0]))
    return tuple(n for n in names if _REMOTE_BIT.fullmatch(n))


def _remote_bit_change(ref: str, a: str | None, b: str | None) -> RemoteBitChange | None:
    if ref.endswith(".Oper.ctlVal"):
        attribute = "ctlVal"
    elif ref.endswith(".stVal"):
        attribute = "stVal"
    else:
        return None
    bits_a, bits_b = _remote_bits(a), _remote_bits(b)
    if not bits_a and not bits_b:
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


#: The instances under a `DOI`, as py61850's compare walks them.
_INSTANCES = ("SDI", "DAI")


def _logical_nodes(ied: ET.Element, wanted: dict[str, set[str]]
                   ) -> dict[tuple[str, str], list[ET.Element]]:
    """`{(ldInst, LN name): [LN, ...]}` for the LNs `wanted` names --
    `{ldInst: {LN name, ...}}` -- found where py61850's compare finds them,
    in an `LDevice` of an access point's `Server`. Nothing is built from an
    LDevice's `inst`: one long `inst` above many LNs would be copied once per
    LN otherwise."""
    found: dict[tuple[str, str], list[ET.Element]] = {}
    for ap in ied:
        if _local(ap.tag) != "AccessPoint":
            continue
        for server in ap:
            if _local(server.tag) != "Server":
                continue
            for device in server:
                if _local(device.tag) != "LDevice":
                    continue
                names = wanted.get(device.get("inst") or "")
                if not names:
                    continue
                for ln in device:
                    tag = _local(ln.tag)
                    if tag == "LN0":
                        name = "LLN0"
                    elif tag == "LN":
                        name = ((ln.get("prefix") or "") + (ln.get("lnClass") or "")
                                + (ln.get("inst") or ""))
                    else:
                        continue
                    if name in names:
                        found.setdefault((device.get("inst") or "", name), []).append(ln)
    return found


def _ln_addresses(ln: ET.Element, ln_ref: str) -> dict[str, str] | None:
    """`{ref: short address}` for every addressed `SDI` and `DAI` of one LN,
    each ref as py61850's compare writes it: `ln_ref`, then the `DOI`, `SDI`
    and `DAI` names, an array element as `name(ix)`. `None` when two of them
    share a ref: what is written twice cannot be read whole.

    Under the limits a Private block is read under, and refused past them
    with `CidError`: `MAX_BLOCK_ELEMENTS` elements, `MAX_NESTING` levels
    (the `DOI` is level 1), refs of `MAX_PATH` characters, and
    `MAX_BLOCK_BYTES` of refs built and addresses read. Every `DOI` and
    `SDI` ref is built, being the prefix of what is inside; a `DAI`'s only
    when it carries an address."""
    budget = _Budget("LN")
    budget.start_block([ln])
    out: dict[str, str] = {}
    clash = False

    def walk(node, ref, depth, tags):
        nonlocal clash
        for child in node:
            tag = _local(child.tag)
            if tag not in tags:
                continue
            if depth > MAX_NESTING:
                raise _too_deep()
            name = child.get("name") or ""
            ix = child.get("ix")
            if len(ref) + 1 + len(name) + (len(ix) + 2 if ix else 0) > MAX_PATH:
                raise _too_long()
            address = None if tag == "DOI" else short_address(child)
            if tag == "DAI" and address is None:
                continue
            here = f"{ref}.{name}({ix})" if ix else f"{ref}.{name}"
            budget.spend(len(here))
            if address is not None:
                budget.spend(len(address))
                clash = clash or here in out
                out[here] = address
            if tag != "DAI":
                walk(child, here, depth + 1, _INSTANCES)

    walk(ln, ln_ref, 1, ("DOI",))
    return None if clash else out


def _whole_lns(candidates, ieds) -> set[str]:
    """Which of `candidates` -- `{LN ref: its rows}` -- the two IEDs bear out
    whole: the LN is in each exactly once, and its rows are exactly every
    addressed `SDI`/`DAI` of it, as `_ln_addresses` reads the two sides.
    Each LN is read and let go before the next, so one LN's budget is the
    most held at once."""
    wanted: dict[str, set[str]] = {}
    for ln_ref in candidates:
        ld, _, name = ln_ref.partition("/")
        wanted.setdefault(ld, set()).add(name)
    found = [_logical_nodes(ied, wanted) for ied in ieds]
    proven = set()
    for ln_ref, rows in candidates.items():
        ld, _, name = ln_ref.partition("/")
        lns = [side.get((ld, name), []) for side in found]
        if any(len(side) != 1 for side in lns):
            continue
        a = _ln_addresses(lns[0][0], ln_ref)
        b = _ln_addresses(lns[1][0], ln_ref) if a is not None else None
        if a is None or b is None:
            continue
        whole = [(ref, a.get(ref), b.get(ref)) for ref in sorted(a.keys() | b.keys())]
        if rows == whole:
            proven.add(ln_ref)
    return proven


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


def classify_short_addresses(rows: Iterable, privates: Iterable[PrivateDiff],
                             a: SclDocument | None = None,
                             b: SclDocument | None = None, *,
                             ied_a: str | None = None,
                             ied_b: str | None = None) -> ShortAddressClasses:
    """Sort short-address differences into findings, noise and the rest.

    `rows` are the short-address differences py61850's compare returns:
    records with `.ref`, `.a` and `.b`, or plain `(ref, a, b)` tuples, mixed
    if need be. `ref` is in 61850 style without the IED name or an FC
    (`CFG/LGOS3.BufOvflCnt.stVal`), `a`/`b` the address on each side or
    `None` where that side's DAI has none. `privates` is `compare_privates`
    for the same IED and the same two documents. Either may be any iterable,
    and every row comes back as a `(ref, a, b)` tuple.

    `a` and `b` are those two documents, and `ied_a`/`ied_b` the IED in
    each, as `compare_privates` takes them: they come together or not at
    all (`TypeError` otherwise), and an IED missing from either is a
    `KeyError`. Without them no LN can be read whole, so nothing is
    **renumbered**; everything else classifies the same.

    **control** -- a row on an `Oper.ctlVal` or an `stVal` where EITHER side
    names a remote bit: it changes what a 61850 operate pulses, or which bit
    the status beside it reads -- onto a remote bit, off one, or from one to
    another, and from or to no address at all. On the reference station
    that was 140 rows on the six 487E-3, remapped on site on purpose. It is
    a finding every time, whatever else is true, and no rule here may turn
    it into noise.

    **renumbered** -- an LGOS or LSVS LN, all at once or not at all. Proven
    only when every row of the LN is `db:<P><a>` -> `db:<P><b>` (same `P`,
    both sides present), every row shares one shift `a -> b` with `a != b`,
    exactly one subscription of the matching type -- `SEL_GooseSubscription`
    for LGOS, `SEL_SVSubscription` for LSVS -- has an `index` going exactly
    `a -> b`, both sides present, AND the rows are the whole LN: read from
    `a` and `b`, the LN is in each IED exactly once and its rows are exactly
    its addressed `SDI`s and `DAI`s, every one. The rows alone are only what
    differs, so an LN half of whose addresses moved showed just the moved
    half. One row off the pattern, an index on one side only, or an LN that
    cannot be read whole, and the whole LN is **other**. The pattern alone
    is not proof: a relay on the reference station has 142 such rows with
    no index change behind them. An LN declared straight under an access
    point, outside any LDevice, is not looked for, and stays **other**.

    **The evidence is used once.** One index move proves at most one LN. Two
    LNs of one class with the same shift, or two subscriptions with the same
    move, prove nothing, and every LN involved is **other**: the SCD would
    have had two of them on one slot, and nothing here says which one the
    subscription supervises -- taking the first in ref order would be a guess
    passed off as noise.

    **other** -- every row not explained above.

    The documents are read under the limits `compare_privates` holds a
    Private block to, and past them raise `CidError`.
    """
    if (a is None) != (b is None) or (a is None) != (ied_a is None) or (a is None and ied_b):
        raise TypeError("classify_short_addresses: os dois documentos vêm juntos, "
                        "com ied_a, ou nenhum deles")
    ieds = None
    if a is not None and b is not None and ied_a is not None:
        ieds = (_ied_element(a, ied_a), _ied_element(b, ied_a if ied_b is None else ied_b))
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

    candidates = []
    for (ln_class, shift), lns in contenders.items():
        found = evidence.get((_SUPERVISION_EVIDENCE[ln_class], shift), [])
        if len(found) == 1 and len(lns) == 1:
            candidates.append((lns[0], shift, found[0]))
        else:
            for key in lns:
                other.extend(by_ln[key])
    whole = (_whole_lns({key[0]: by_ln[key] for key, _, _ in candidates}, ieds)
             if ieds is not None and candidates else set())
    renumbered = []
    for key, shift, proof in candidates:
        if key[0] in whole:
            renumbered.append(Renumbering(key[0], key[1], shift[0], shift[1],
                                          tuple(by_ln[key]), proof))
        else:
            other.extend(by_ln[key])
    return ShortAddressClasses(tuple(control),
                               tuple(sorted(renumbered, key=lambda r: r.ln)),
                               tuple(sorted(other, key=_row_order)))
