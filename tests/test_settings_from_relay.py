"""A settings file served by the relay itself, not extracted from an RDB.

Read over MMS, a SEL-4xx spells `SET_*.TXT` differently from QuickSet: every
name comes quoted (`"OUT201","..."`), a plain value comes bare (`"EMMSFS",Y`),
and an `[IOBOARDS]` block sits between `[INFO]` and the data. Taken as they
came, a 411L R133's 39 groups had no name in common with the same relay's RDB:
38,313 settings, every one of them on one side only. The 751, 2414 and 2440
serve the RDB's own spelling.
"""

from __future__ import annotations

from pathlib import Path

from sellib.rdb import relay_meta
from sellib.settings import parse_settings_file

_INFO = b'[INFO]\r\nRELAYTYPE=SEL-411L\r\nPARTNO=0411L0X6X5C7D0XH5D424XX\r\n'
_FROM_RELAY = (_INFO
               + b'[IOBOARDS]\r\nINT4_P, , , 24, 8, 0, 0, 1\r\nCFSINT2, , , 8, 15, 0, 0, 2\r\n'
               + b'[O1]\r\n"OUT201","TPA1 AND NOT 3PT # ABRIR"\r\n"EMMSFS",Y\r\n"IN101PU",0.1250\r\n')
_FROM_RDB = (_INFO
             + b'[O1]\r\nOUT201,"TPA1 AND NOT 3PT # ABRIR"\r\nEMMSFS,"Y"\r\nIN101PU,"0.1250"\r\n')


def _parse(folder: Path, data: bytes):
    folder.mkdir()
    path = folder / "SET_O1.TXT"
    path.write_bytes(data)
    return parse_settings_file(path)


def _relay(tmp_path: Path, relaytype: str, files: dict[str, bytes]) -> str:
    relay = tmp_path / "Relays" / "R1"
    (relay / "Misc").mkdir(parents=True)
    (relay / "Misc" / "Cfg.txt").write_bytes(
        f"[INFO]\r\nRELAYTYPE={relaytype}\r\n".encode())
    for name, data in files.items():
        (relay / name).write_bytes(data)
    return "R1"


def test_a_file_from_the_relay_reads_the_same_as_from_the_rdb(tmp_path):
    relay = _parse(tmp_path / "relay", _FROM_RELAY)
    rdb = _parse(tmp_path / "rdb", _FROM_RDB)
    assert [(ln.key, ln.value) for ln in relay.lines] == [
        ("OUT201", "TPA1 AND NOT 3PT # ABRIR"), ("EMMSFS", "Y"), ("IN101PU", "0.1250")]
    assert [(ln.key, ln.value) for ln in relay.lines] == [
        (ln.key, ln.value) for ln in rdb.lines]
    assert relay.section == rdb.section == "O1"
    assert relay.info == rdb.info


def test_line_numbers_still_point_into_the_relays_own_file(tmp_path):
    """The screen prints `SET_O1.TXT:8`, and whoever opens the file that came
    off the relay has to find the setting on that line."""
    assert _parse(tmp_path / "relay", _FROM_RELAY).lines[0].lineno == 8


def test_a_line_of_data_that_is_no_setting_is_counted(tmp_path):
    """It is still dropped -- an RDB has them, text with a line break in it --
    but whoever compares the file has to know it was not read whole."""
    parsed = _parse(tmp_path / "relay", _FROM_RELAY + b'EMMSFS = Y\r\n"IN 102","x"\r\n\r\n')
    assert parsed.unread == [11, 12]
    assert len(parsed.lines) == 3
    assert _parse(tmp_path / "whole", _FROM_RELAY).unread == []


def test_the_address_of_a_2414_and_a_2440_is_read(tmp_path):
    """Both keep IPADDR in `set_P1.txt` like the 751, and both came out with no
    address at all: their family reads as "2xx", which had no file named."""
    for model in ("2414", "2440"):
        root = tmp_path / model
        name = _relay(root, f"SEL-{model}",
                      {"set_P1.txt": b'[P1]\r\nIPADDR,"192.0.2.36"\r\n'})
        assert relay_meta(root, name) == (model, "192.0.2.36")


def test_the_address_is_read_with_a_quoted_name(tmp_path):
    name = _relay(tmp_path, "SEL-411L", {"SET_P5.TXT": (
        b'[P5]\r\n"IPADDRE",198.51.100.9/24\r\n"IPADDR",192.0.2.25/24\r\n')})
    assert relay_meta(tmp_path, name) == ("411L", "192.0.2.25")
