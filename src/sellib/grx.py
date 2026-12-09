"""
Reading SEL Grid exports (`.grx`) into the same shape as an RDB extraction.

SEL Grid is the successor of AcSELerator QuickSet, and its project export is a
`.grx`. Measured on `SE_SUCURI_R16_09_12_2026_Grid.grx` (18 IEDs, schema
`0.101.13`, `import_inventory_version` `2.1`):

    <name>.grx                     a ZIP
        inventory.json             the whole project (2 MB for 18 IEDs)
        devices/<uuid>.zip         one per tree node; EMPTY (22 bytes) here

    inventory.json
        source_metadata            database / schema / interface versions
        folders[], asset_nodes[]   the project tree
        devices[]                  name, device_type_name, fid, path, ...
                                   and passwords[] -- IN CLEAR TEXT
        working_copies_content[]   id, settings_version,
                                   settings_content = base64 of a ZIP

    settings_content (a ZIP whose separator is a backslash)
        <relay>\\Relays\\<relay>\\SET_G1.TXT, SET_L1.TXT, ...
        <relay>\\Relays\\<relay>\\Misc\\CFG.TXT, Device.txt, ...

Below `Relays\\` that is exactly the RDB's storage tree, and the `SET_*.TXT`
are the QuickSet text format byte for byte (`KEY,"VALUE"\\x1c\\r\\n`, the same
`[INFO]` header). So a GRX is extracted into `Relays/<relay>/...` like an
RDB, and every reader of an extraction (`sellib.selogic.model.normalize_relay`,
`rdb.relay_meta`) works on it unchanged.

Four things this module does on purpose:

* **The inventory never reaches the disk.** It carries each device's access
  passwords in clear text, and the extraction directory lives in a cache shared
  between visitors. Only the files under `Relays\\` are written.
* **It shares the RDB's content cache** (`<cache>/<sha256>/`, original kept as
  `source.grx`) through `rdb.cache_upload_stream`: same lock per hash, same
  `meta.json`-last rule, same sweeper.
* **Every relay with settings is listed**, not only those with a `.gle` --
  unlike `RdbInfo.relays` from an RDB. A GRX carries no logic diagram at all.
* **Two devices with the same name do not overwrite each other**: the second
  becomes `<name> (2)`. Silently comparing whichever was written last would
  be worse than a suffix.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import re
import shutil
import zipfile
import zlib
from pathlib import Path

from sellib import rdb
from sellib.rdb import GleEntry, RdbInfo, RelayEntry
from sellib.settings import iter_settings_files

#: The original's name inside the cache entry, beside an RDB's `source.rdb`.
SOURCE_NAME = "source.grx"

INVENTORY = "inventory.json"

#: Ceilings against a hostile or broken file. The measured export is 2 MB of
#: inventory and ~40 kB per settings file; these sit orders of magnitude above.
_MAX_INVENTORY = 1 << 30
_MAX_MEMBER = 64 << 20

_SEP_RE = re.compile(r"[\\/]")

#: What a damaged ZIP raises from inside `zipfile`. None of it is a
#: ValueError, and all of it is the file's fault, not the server's -- so it is
#: turned into one, which is what the upload route answers with a 400.
_ZIP_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError)
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _check_is_grx(path: Path) -> None:
    """Refuse anything that is not a GRX before it touches the cache."""
    with path.open("rb") as fh:
        head = fh.read(8)
    if head == _OLE_MAGIC:
        raise ValueError("é um RDB do QuickSet, não um GRX — envie com a "
                         "extensão .rdb")
    if not zipfile.is_zipfile(path):
        raise ValueError("não é um GRX do SEL Grid (arquivo ZIP)")
    try:
        with zipfile.ZipFile(path) as z:
            try:
                info = z.getinfo(INVENTORY)
            except KeyError:
                raise ValueError("ZIP sem inventory.json — não é uma "
                                 "exportação do SEL Grid") from None
    except _ZIP_ERRORS as e:
        raise ValueError(f"ZIP corrompido: {e}") from None
    if info.file_size > _MAX_INVENTORY:
        raise ValueError("inventory.json grande demais")


def _read_inventory(grx_path: Path) -> dict:
    try:
        with zipfile.ZipFile(grx_path) as z:
            raw = z.read(INVENTORY)
    except _ZIP_ERRORS as e:
        raise ValueError(f"inventory.json ilegível: {e}") from None
    try:
        inv = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"inventory.json ilegível: {e}") from None
    if not isinstance(inv, dict):
        raise ValueError("inventory.json não é um objeto")
    return inv


def _relay_members(inner: zipfile.ZipFile) -> dict[str, list[tuple[list[str], zipfile.ZipInfo]]]:
    """Group a working copy's files by relay: `{relay: [(rest, info), ...]}`.

    `rest` is the path below `Relays/<relay>/`. Anything outside a `Relays`
    folder is not QuickSet-shaped and is left out. A `..`, an empty name or a
    NUL inside the part that becomes a path is refused outright -- that part is
    joined under the cache, so it is the zip-slip surface.
    """
    out: dict[str, list[tuple[list[str], zipfile.ZipInfo]]] = {}
    for info in inner.infolist():
        if info.is_dir():
            continue
        parts = [p for p in _SEP_RE.split(info.filename) if p]
        lowered = [p.lower() for p in parts]
        if "relays" not in lowered:
            continue
        below = parts[lowered.index("relays") + 1:]
        if len(below) < 2:
            continue
        if any(p in (".", "..") or "\x00" in p for p in below):
            raise ValueError(f"caminho inválido no GRX: {info.filename!r}")
        if info.file_size > _MAX_MEMBER:
            raise ValueError(f"arquivo grande demais no GRX: {info.filename!r}")
        out.setdefault(below[0], []).append((below[1:], info))
    return out


def _free_name(name: str, taken: set[str]) -> str:
    if name not in taken:
        return name
    n = 2
    while f"{name} ({n})" in taken:
        n += 1
    return f"{name} ({n})"


def _extract_and_collect(grx_path: Path, target_dir: Path,
                         on_progress=None) -> list[RelayEntry]:
    """Write every working copy's `Relays/` tree under `target_dir`.

    Raises `ValueError` when the export holds no relay settings at all: a GRX
    exported without its working copies is not something to compare, and an
    entry listing "0 IED(s)" would only say so later and less clearly.
    """
    inv = _read_inventory(grx_path)
    copies = inv.get("working_copies_content") or []

    if target_dir.exists():
        shutil.rmtree(target_dir)
    relays_root = target_dir / "Relays"
    relays_root.mkdir(parents=True, exist_ok=True)

    taken: set[str] = set()
    total = len(copies) or 1
    for i, wc in enumerate(copies):
        if on_progress is not None:
            on_progress(i, total, "Extraindo ajustes do GRX")
        blob = (wc or {}).get("settings_content") if isinstance(wc, dict) else None
        if not blob:
            continue
        try:
            raw = base64.b64decode(blob, validate=True)
            inner = zipfile.ZipFile(io.BytesIO(raw))
        except (binascii.Error, ValueError, zipfile.BadZipFile) as e:
            raise ValueError(
                f"ajustes ilegíveis no GRX (cópia {wc.get('id', '?')}): {e}"
            ) from None
        try:
            with inner:
                for relay, members in _relay_members(inner).items():
                    name = _free_name(relay, taken)
                    taken.add(name)
                    base = relays_root / name
                    for rest, info in members:
                        out = base.joinpath(*rest)
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_bytes(inner.read(info))
        except _ZIP_ERRORS as e:
            raise ValueError(
                f"ajustes ilegíveis no GRX (cópia {wc.get('id', '?')}): {e}"
            ) from None

    relays = scan_existing(target_dir)
    if not relays:
        raise ValueError("nenhum relé com ajustes neste GRX")
    return relays


def scan_existing(extract_dir: Path) -> list[RelayEntry]:
    """The relays of an extraction: every `Relays/<name>/` with a `SET_*.TXT`.

    Not `rdb._scan_existing`, which lists only relays that own a `.gle`: a GRX
    has none, so that rule would list nothing. A `.gle` found under `Misc/` is
    still reported, should a future Grid export start carrying them.
    """
    relays_dir = extract_dir / "Relays"
    out: list[RelayEntry] = []
    if not relays_dir.is_dir():
        return out
    for relay_path in sorted(relays_dir.iterdir()):
        if not relay_path.is_dir():
            continue
        if next(iter_settings_files(relay_path), None) is None:
            continue
        gles: list[GleEntry] = []
        misc = relay_path / "Misc"
        if misc.is_dir():
            for g in sorted(misc.iterdir()):
                if g.is_file() and g.suffix.lower() == ".gle":
                    gles.append(GleEntry(
                        name=g.stem, filename=g.name,
                        rel_path=f"Relays/{relay_path.name}/Misc/{g.name}",
                        fs_path=g,
                    ))
        model, ip = rdb.relay_meta(extract_dir, relay_path.name)
        out.append(RelayEntry(name=relay_path.name, gles=gles,
                              model=model, ip=ip))
    return out


def process_upload_stream(source, length: int, filename: str,
                          cache_root: Path | None = None,
                          on_progress=None) -> RdbInfo:
    """Put a `.grx` into the content cache and extract its relays.

    Same contract as `rdb.process_upload_stream`, and the same `RdbInfo` back:
    `rdb_path` points at the cached `source.grx`, `extract_dir` at a tree the
    settings readers already understand.
    """
    if length <= 0:
        raise ValueError("arquivo GRX vazio")
    return rdb.cache_upload_stream(
        source, length, rdb.safe_upload_name(filename, ".grx"),
        source_name=SOURCE_NAME, check=_check_is_grx,
        extract=_extract_and_collect, scan=scan_existing,
        cache_root=cache_root, on_progress=on_progress,
    )


def process_upload(data: bytes, filename: str,
                   cache_root: Path | None = None,
                   on_progress=None) -> RdbInfo:
    """`process_upload_stream` over bytes already in hand."""
    if not data:
        raise ValueError("arquivo GRX vazio")
    return process_upload_stream(io.BytesIO(data), len(data), filename,
                                 cache_root=cache_root,
                                 on_progress=on_progress)
