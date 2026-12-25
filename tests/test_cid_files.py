"""Getting from what a SEL relay serves to the SCL inside it.

Measured on 28 relays of one station (2026-12-22, read-only): every CID is
named `SET_61850.CID` and is a raw zlib stream (`78 01`) holding a single-IED
SCL of 0.8 to 1.7 MB. It sits in `/SETTINGS/` on the 487E-5S/-5P, SEL-401
and 411L, and at the root on the 751, 311C-1, 2440 and 2414, and `/CFG.XML`
says which: a `SettingClass` whose `classLongName` is `IEC 61850 CID`.

The CID comes off a relay over MMS file services, so it is no more trusted
than an upload: a DTD is refused and the inflated size is capped, because a
zlib stream is exactly the shape a decompression bomb takes.

`short_address` is what py61850's vendor-neutral compare calls on every DAI.
The 311C-1's CID writes SEL's address as `esel:datasrc` where every other
relay writes `sAddr`; the values matched 4,107 of 4,107, so reading either
one is what keeps that relay from reporting thousands of false differences.
"""
from __future__ import annotations

import zlib
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from py61850.scl import DtdNotAllowed

from sellib.cid import (
    MAX_CID_BYTES,
    CidError,
    CidTooLarge,
    cid_path,
    inflate_cid,
    short_address,
)

FIXTURES = Path(__file__).parent / "fixtures"

SCL = (b'<?xml version="1.0" encoding="utf-8"?>\n'
       b'<SCL xmlns="http://www.iec.ch/61850/2003/SCL" version="2007" '
       b'revision="B" release="4"><Header id="h"/></SCL>\n')

DTD_SCL = (b'<?xml version="1.0"?><!DOCTYPE SCL [<!ENTITY a "AAAA">]>'
           b'<SCL xmlns="http://www.iec.ch/61850/2003/SCL">&a;</SCL>')


def _deflate_spaces(n: int) -> bytes:
    """A zlib stream of an SCL padded to `n` bytes, built without holding the
    `n` bytes in memory -- the shape of a decompression bomb."""
    head, tail = b"<SCL>", b"</SCL>"
    pad = n - len(head) - len(tail)
    comp = zlib.compressobj()
    out = [comp.compress(head)]
    chunk = b" " * (1 << 20)
    while pad > 0:
        piece = chunk[:pad]
        out.append(comp.compress(piece))
        pad -= len(piece)
    out.append(comp.compress(tail))
    out.append(comp.flush())
    return b"".join(out)


class TestInflateCid:
    def test_a_raw_zlib_stream_comes_back_as_the_scl_inside_it(self):
        """What every one of the 28 relays serves: `78 01`, raw zlib."""
        raw = zlib.compress(SCL, 1)
        assert raw[:2] == b"\x78\x01"
        assert inflate_cid(raw) == SCL

    def test_any_zlib_compression_level_is_read(self):
        assert inflate_cid(zlib.compress(SCL, 9)) == SCL

    def test_plain_xml_passes_through_untouched(self):
        """A CID copied off a relay by another tool may already be inflated."""
        assert inflate_cid(SCL) == SCL

    def test_plain_xml_with_a_byte_order_mark_and_leading_space_passes(self):
        data = b"\xef\xbb\xbf  \r\n" + SCL
        assert inflate_cid(data) == data

    def test_a_dtd_inside_the_zlib_stream_is_refused(self):
        with pytest.raises(DtdNotAllowed):
            inflate_cid(zlib.compress(DTD_SCL))

    def test_a_dtd_in_plain_xml_is_refused(self):
        with pytest.raises(DtdNotAllowed):
            inflate_cid(DTD_SCL)

    def test_an_inflated_size_at_the_cap_is_accepted(self):
        data = b"<SCL>" + b" " * 989 + b"</SCL>"
        assert len(data) == 1000
        assert inflate_cid(zlib.compress(data), max_bytes=1000) == data

    def test_one_byte_over_the_cap_is_refused(self):
        data = b"<SCL>" + b" " * 990 + b"</SCL>"
        with pytest.raises(CidTooLarge):
            inflate_cid(zlib.compress(data), max_bytes=1000)

    def test_plain_xml_over_the_cap_is_refused_too(self):
        """One rule for both shapes: what comes back never exceeds the cap."""
        data = b"<SCL>" + b" " * 990 + b"</SCL>"
        with pytest.raises(CidTooLarge):
            inflate_cid(data, max_bytes=1000)

    def test_the_default_cap_refuses_a_bomb_and_admits_a_real_sized_cid(self):
        """Real CIDs are under 2 MB. A stream that inflates past the default
        cap is refused; one of a real CID's size is not."""
        assert len(inflate_cid(_deflate_spaces(2 * 1024 * 1024))) == 2 * 1024 * 1024
        with pytest.raises(CidTooLarge):
            inflate_cid(_deflate_spaces(MAX_CID_BYTES + 1))

    def test_a_truncated_zlib_stream_is_an_error_and_not_half_a_document(self):
        raw = zlib.compress(SCL * 50)
        with pytest.raises(CidError):
            inflate_cid(raw[: len(raw) // 2])

    def test_a_corrupt_zlib_stream_is_an_error(self):
        raw = bytearray(zlib.compress(SCL * 50))
        raw[10:20] = b"\xff" * 10
        with pytest.raises(CidError):
            inflate_cid(bytes(raw))

    @pytest.mark.parametrize("raw", [b"", b"PK\x03\x04rest-of-a-zip", b"SET_61850"])
    def test_bytes_that_are_neither_zlib_nor_xml_are_an_error(self, raw):
        with pytest.raises(CidError):
            inflate_cid(raw)

    def test_the_errors_are_value_errors(self):
        """A caller that already catches `ValueError` for a bad file keeps
        catching these."""
        assert issubclass(CidTooLarge, CidError)
        assert issubclass(CidError, ValueError)


class TestCidPath:
    def test_a_cid_declared_at_the_root_is_read_with_forward_slashes(self):
        """2414, 2440, 751, 311C-1: `classFilePath="\\"`."""
        cfg = (FIXTURES / "cfg_cid_at_root.xml").read_bytes()
        assert cid_path(cfg) == "/SET_61850.CID"

    def test_a_cid_declared_in_settings_keeps_the_folder(self):
        """487E-5S/-5P, 401, 411L: `classFilePath="\\SETTINGS\\"`."""
        cfg = (FIXTURES / "cfg_cid_in_settings.xml").read_bytes()
        assert cid_path(cfg) == "/SETTINGS/SET_61850.CID"

    def test_a_cfg_without_the_cid_entry_answers_none(self):
        """The caller then probes `/SETTINGS/` and `/` itself."""
        cfg = (FIXTURES / "cfg_without_cid.xml").read_bytes()
        assert cid_path(cfg) is None

    def test_only_the_iec_61850_cid_class_is_taken(self):
        """The root fixture lists a logic-settings class FIRST, under
        `\\SETTINGS\\`. Taking the first SettingClass would answer
        `/SETTINGS/SET_L1.TXT`."""
        cfg = (FIXTURES / "cfg_cid_at_root.xml").read_bytes()
        assert cid_path(cfg) != "/SETTINGS/SET_L1.TXT"

    @pytest.mark.parametrize(("folder", "expected"), [
        ("SETTINGS\\", "/SETTINGS/SET_61850.CID"),
        ("\\SETTINGS", "/SETTINGS/SET_61850.CID"),
        ("", "/SET_61850.CID"),
    ])
    def test_the_folder_is_made_absolute_and_separated(self, folder, expected):
        cfg = (b'<IedDescription><SettingClasses><SettingClass '
               b'classLongName="IEC 61850 CID" classFilename="SET_61850.CID" '
               b'classFilePath="' + folder.encode() + b'"/></SettingClasses>'
               b'</IedDescription>')
        assert cid_path(cfg) == expected

    def test_an_entry_naming_no_file_answers_none(self):
        cfg = (b'<IedDescription><SettingClasses><SettingClass '
               b'classLongName="IEC 61850 CID" classFilePath="\\"/>'
               b'</SettingClasses></IedDescription>')
        assert cid_path(cfg) is None

    def test_a_cfg_declaring_a_dtd_is_not_read(self):
        """The entry is there and valid, so an answer other than None means
        the DTD reached the parser."""
        cfg = (b'<?xml version="1.0"?><!DOCTYPE IedDescription [<!ENTITY a "x">]>'
               b'<IedDescription><SettingClasses><SettingClass '
               b'classLongName="IEC 61850 CID" classFilename="SET_61850.CID" '
               b'classFilePath="\\"/></SettingClasses></IedDescription>')
        assert cid_path(cfg) is None

    def test_an_unreadable_cfg_answers_none_rather_than_raising(self):
        """A truncated download of CFG.XML must leave the caller its fallback."""
        cfg = (FIXTURES / "cfg_cid_at_root.xml").read_bytes()
        assert cid_path(cfg[: len(cfg) // 2]) is None


def _dai(attrs: str) -> ET.Element:
    return ET.fromstring(
        '<DAI xmlns="http://www.iec.ch/61850/2003/SCL" '
        'xmlns:esel="http://www.selinc.com/2006/61850" name="stVal" '
        + attrs + "/>")


class TestShortAddress:
    def test_sAddr_is_read(self):
        assert short_address(_dai('sAddr="db:IN101"')) == "db:IN101"

    def test_esel_datasrc_is_read_when_there_is_no_sAddr(self):
        """The 311C-1's CID: `esel:datasrc` in place of `sAddr`."""
        assert short_address(_dai('esel:datasrc="db:IN101"')) == "db:IN101"

    def test_sAddr_wins_when_both_are_written(self):
        dai = _dai('sAddr="db:IN101" esel:datasrc="db:IN102"')
        assert short_address(dai) == "db:IN101"

    def test_an_empty_sAddr_falls_through_to_datasrc(self):
        dai = _dai('sAddr="" esel:datasrc="db:IN102"')
        assert short_address(dai) == "db:IN102"

    def test_a_dai_with_neither_has_no_short_address(self):
        assert short_address(_dai("")) is None

    def test_datasrc_in_another_namespace_is_not_read(self):
        """Only SEL's namespace is SEL's grammar; another vendor's `datasrc`
        is not a short address."""
        dai = ET.fromstring(
            '<DAI xmlns:x="http://example.com/other" name="stVal" '
            'x:datasrc="db:IN101"/>')
        assert short_address(dai) is None
