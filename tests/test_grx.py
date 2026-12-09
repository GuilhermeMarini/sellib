"""Getting a SEL Grid `.grx` into the content cache, in the RDB's own layout.

A `.grx` is a ZIP whose `inventory.json` carries, per device, a base64 ZIP of
the very same `SET_*.TXT` an RDB holds (see the docstring of `sellib/grx.py`,
measured on a real 18-IED export). Each test below names the production change
that would make it fail.

Everything runs on a synthetic GRX built here and a `tmp_path` cache root. A
real export is NOT used: it carries the devices' passwords in clear text.
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path

import cfbwrite as cfb
import pytest

from sellib import grx, rdb
from sellib.selogic.catalog import family_from_relaytype
from sellib.selogic.model import normalize_relay

FS = "\x1c"
SECRET = "S3nh4-Do-Rele"        # a password that must never reach the disk

PA = "QPC1_PA1_UPC1"
MU = "QMUB1_MU1"


def _settings(section: str, relaytype: str, **pairs: str) -> bytes:
    head = (f"[INFO]\r\nRELAYTYPE={relaytype}\r\n"
            f"FID={relaytype}-RXXX-VX-Z000000-DXXXXXXXX\r\n[{section}]\r\n")
    body = "".join(f'{k},"{v}"{FS}\r\n' for k, v in pairs.items())
    return (head + body).encode("latin-1")


def _relay_zip(folder: str, relay: str, relaytype: str, files: dict) -> bytes:
    """One working copy, laid out as Grid writes it: `<folder>\\Relays\\<relay>\\...`
    with BACKSLASH separators and an upper-case `Misc\\CFG.TXT`."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        base = f"{folder}\\Relays\\{relay}\\"
        z.writestr(base + "Misc\\CFG.TXT",
                   f"[INFO]\r\nRELAYTYPE={relaytype.replace('SEL-', '')}\r\n")
        z.writestr(base + "Misc\\Comments.json", b"[]")
        for name, data in files.items():
            z.writestr(base + name, data)
    return buf.getvalue()


def _device(dev_id: str, name: str, relaytype: str) -> dict:
    return {
        "id": dev_id, "name": name, "device_type_name": relaytype,
        "path": f"/SE TESTE/{name}",
        "working_copy": {"id": dev_id},
        "passwords": [{"level": "ACC", "password": SECRET}],
        "connection": {"communication_channel": {"credentials": SECRET}},
    }


def _grx_bytes(copies: list[tuple[str, str, str, bytes]]) -> bytes:
    """`copies` = [(dev_id, name, relaytype, settings_zip), ...]."""
    inv = {
        "source_metadata": {"import_inventory_version": "2.1"},
        "folders": [], "asset_nodes": [],
        "devices": [_device(i, n, t) for i, n, t, _ in copies],
        "working_copies_content": [
            {"id": i, "settings_version": "1",
             "settings_content": base64.b64encode(blob).decode("ascii")}
            for i, _, _, blob in copies
        ],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("inventory.json", json.dumps(inv))
        for i, *_ in copies:
            z.writestr(f"devices/{i}.zip", b"PK\x05\x06" + b"\0" * 18)
    return buf.getvalue()


def _pa_zip(relay: str = PA, ulcl: str = "52AA1 AND 52AB1") -> bytes:
    return _relay_zip(relay, relay, "SEL-487E-5", {
        "SET_G1.TXT": _settings("G1", "SEL-487E-5", SID="SE TESTE", RID=relay),
        "SET_S1.TXT": _settings("S1", "SEL-487E-5", ULCL1=ulcl),
        "SET_P5.TXT": _settings("P5", "SEL-487E-5", IPADDR="10.0.0.35/24"),
    })


def _mu_zip() -> bytes:
    return _relay_zip(MU, MU, "SEL-401", {
        "SET_G1.TXT": _settings("G1", "SEL-401", SID="SE TESTE", RID=MU),
    })


def _stream(name: str, data: bytes) -> cfb.Entry:
    return cfb.Entry(name=name, is_storage=False, size=len(data),
                     read=lambda d=data: d, children=[])


def _storage(name: str, children) -> cfb.Entry:
    return cfb.Entry(name=name, is_storage=True, size=0, read=None,
                     children=list(children))


@pytest.fixture
def data() -> bytes:
    return _grx_bytes([("d-pa", PA, "SEL-487E-5", _pa_zip()),
                       ("d-mu", MU, "SEL-401", _mu_zip())])


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return tmp_path / "cache"


# -----------------------------------------------------------------------------
# Extraction
# -----------------------------------------------------------------------------

class TestExtraction:

    def test_relays_land_in_the_rdb_layout(self, data, cache):
        """Below `Relays\\` a working copy IS an RDB's storage tree, so it is
        written as `Relays/<relay>/...`. Fails if the backslash separator is
        taken literally (one file per relay named `...\\SET_G1.TXT`) or if the
        device folder in front of `Relays` leaks into the path -- either way
        `normalize_relay` would find no settings."""
        info = grx.process_upload(data, "SE TESTE.grx", cache_root=cache)
        d = info.extract_dir / "Relays"
        assert (d / PA / "SET_S1.TXT").is_file()
        assert (d / PA / "Misc" / "CFG.TXT").is_file()
        assert (d / MU / "SET_G1.TXT").is_file()
        assert sorted(p.name for p in d.iterdir()) == [MU, PA]

    def test_every_relay_with_settings_is_listed_without_a_gle(self, data, cache):
        """A GRX carries no logic diagram. Fails if the GRX scan reuses the
        RDB's rule (`RelayEntry` only for relays that own a `.gle`), which
        would list nothing at all."""
        info = grx.process_upload(data, "x.grx", cache_root=cache)
        assert [r.name for r in info.relays] == [MU, PA]
        assert all(r.gles == [] for r in info.relays)

    def test_model_comes_from_the_upper_case_cfg(self, data, cache):
        """Grid writes `Misc/CFG.TXT`, QuickSet `Misc/Cfg.txt`. Fails if
        `rdb._read_relay_model` goes back to the exact name: every GRX relay
        then has no model and no family."""
        info = grx.process_upload(data, "x.grx", cache_root=cache)
        by_name = {r.name: r for r in info.relays}
        assert by_name[PA].model == "487E-5"
        assert by_name[MU].model == "401"
        assert by_name[PA].ip == "10.0.0.35"
        assert family_from_relaytype(by_name[PA].model) == "4xx"

    def test_the_inventory_never_reaches_the_extraction(self, data, cache):
        """`inventory.json` carries every device's password in clear text, and
        the extraction sits in a cache shared between callers. Fails if the
        extractor ever writes the inventory, or anything taken from
        `devices[]`, next to the settings."""
        info = grx.process_upload(data, "x.grx", cache_root=cache)
        files = [p for p in info.extract_dir.rglob("*") if p.is_file()]
        assert files
        assert not any(p.name.lower() == "inventory.json" for p in files)
        for p in files:
            assert SECRET.encode() not in p.read_bytes(), p

    def test_the_original_is_kept_as_source_grx(self, data, cache):
        info = grx.process_upload(data, "x.grx", cache_root=cache)
        assert info.rdb_path == cache / info.sha256 / "source.grx"
        assert info.rdb_path.read_bytes() == data
        assert info.display_name == "x.grx"

    def test_a_second_upload_reuses_and_keeps_its_own_name(self, data, cache):
        first = grx.process_upload(data, "a.grx", cache_root=cache)
        second = grx.process_upload(data, "b.grx", cache_root=cache)
        assert first.reused is False
        assert second.reused is True
        assert second.display_name == "b.grx"
        assert [r.name for r in second.relays] == [MU, PA]

    def test_two_devices_with_one_name_do_not_overwrite_each_other(self, cache):
        """Fails if the second working copy is written over the first: a
        comparator would then show one relay, holding whichever was last."""
        data = _grx_bytes([("d1", PA, "SEL-487E-5", _pa_zip(ulcl="A")),
                           ("d2", PA, "SEL-487E-5", _pa_zip(ulcl="B"))])
        info = grx.process_upload(data, "x.grx", cache_root=cache)
        assert [r.name for r in info.relays] == [PA, f"{PA} (2)"]
        d = info.extract_dir / "Relays"
        assert b'ULCL1,"A"' in (d / PA / "SET_S1.TXT").read_bytes()
        assert b'ULCL1,"B"' in (d / f"{PA} (2)" / "SET_S1.TXT").read_bytes()

    def test_a_grx_relay_normalises_like_an_rdb_relay(self, tmp_path, data, cache):
        """The point of the module: the same settings from QuickSet and from
        Grid come out as the same comparable model. Fails if a GRX relay does
        not normalise (no groups) or reads its values differently."""
        g = grx.process_upload(data, "x.grx", cache_root=cache)
        path = tmp_path / "qs.rdb"
        cfb.write_ole(path, [_storage("Relays", [_storage(PA, [
            _stream("SET_S1.TXT", _settings("S1", "SEL-487E-5",
                                            ULCL1="52AA1 AND 52AB1")),
            _storage("Misc", [_stream("Cfg.txt", b"RELAYTYPE = SEL-487E-5\r\n"),
                              _stream("GL1.gle", b"<editor/>")]),
        ])])])
        r = rdb.process_upload(path.read_bytes(), "qs.rdb", cache_root=cache)
        from_grx = normalize_relay(g.extract_dir / "Relays" / PA, "4xx")
        from_rdb = normalize_relay(r.extract_dir / "Relays" / PA, "4xx")
        assert "S1" in from_grx.groups
        a = from_grx.groups["S1"].variables["ULCL1"].fields[0].raw
        b = from_rdb.groups["S1"].variables["ULCL1"].fields[0].raw
        assert a == b == "52AA1 AND 52AB1"


# -----------------------------------------------------------------------------
# What is refused, and that a refusal leaves the cache alone
# -----------------------------------------------------------------------------

class TestRefusals:

    def test_a_path_climbing_out_of_the_cache_is_refused(self, tmp_path, cache):
        """The part of a member's name below `Relays\\` is joined under the
        cache. Fails if `..` is not refused there (zip-slip)."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(f"{PA}\\Relays\\{PA}\\SET_G1.TXT",
                       _settings("G1", "SEL-487E-5", RID=PA))
            z.writestr(f"{PA}\\Relays\\..\\..\\..\\evil.txt", b"owned")
        data = _grx_bytes([("d", PA, "SEL-487E-5", buf.getvalue())])
        with pytest.raises(ValueError, match="caminho inválido"):
            grx.process_upload(data, "x.grx", cache_root=cache)
        assert not any(p.name == "evil.txt" for p in tmp_path.rglob("*"))

    def test_a_zip_without_inventory_is_not_a_grx(self, cache):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("leia-me.txt", b"oi")
        with pytest.raises(ValueError, match="inventory.json"):
            grx.process_upload(buf.getvalue(), "x.grx", cache_root=cache)

    def test_garbage_is_not_a_grx(self, cache):
        with pytest.raises(ValueError):
            grx.process_upload(b"nao sou zip" * 50, "x.grx", cache_root=cache)

    def test_an_rdb_sent_as_grx_says_so(self, tmp_path, cache):
        """The commonest mix-up gets a message that names the fix."""
        path = tmp_path / "a.rdb"
        cfb.write_ole(path, [_stream("Info", b"QS")])
        with pytest.raises(ValueError, match=r"\.rdb"):
            grx.process_upload(path.read_bytes(), "a.grx", cache_root=cache)

    def test_an_export_without_settings_is_refused(self, cache):
        """A GRX exported without its working copies has nothing to compare;
        refusing says so at upload instead of listing "0 IED(s)"."""
        with pytest.raises(ValueError, match="nenhum relé"):
            grx.process_upload(_grx_bytes([]), "x.grx", cache_root=cache)

    def test_a_refused_file_never_creates_a_cache_entry(self, cache):
        """The format check runs BEFORE the cache is touched. Fails if it
        moves after `entry_for`/`os.replace`: a refused file would leave a
        `source.grx` behind with no `meta.json`."""
        junk = b"nao sou zip" * 50
        with pytest.raises(ValueError):
            grx.process_upload(junk, "x.grx", cache_root=cache)
        assert not (cache / rdb.sha256_bytes(junk)).exists()

    def test_a_grx_renamed_to_rdb_cannot_wipe_the_grx_extraction(self, data, cache):
        """Same bytes, same sha256, same cache entry. The RDB extractor starts
        with `rmtree(extracted/)`, and olefile only complains after that -- so
        before the magic-byte check, a `.grx` renamed `.rdb` deleted the GRX
        extraction out from under whoever was using it. Fails if
        `rdb._check_is_rdb` stops running before the cache is touched."""
        from olefile.olefile import OleFileError

        info = grx.process_upload(data, "x.grx", cache_root=cache)
        with pytest.raises(OleFileError, match=r"\.grx"):
            rdb.process_upload(data, "x.rdb", cache_root=cache)
        assert (info.extract_dir / "Relays" / PA / "SET_S1.TXT").is_file()
        assert (cache / info.sha256 / "meta.json").is_file()
        assert grx.process_upload(data, "y.grx", cache_root=cache).reused
