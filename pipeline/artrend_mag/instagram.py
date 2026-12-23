"""Durable, account-wide hourly Instagram carousel/Reels publisher.

Discovery is offline, including with publishing disabled. Media and captions are immutable
snapshots; SQLite plus a process lock reserve a global hourly slot before any publish work.
An interrupted attempt or an ambiguous media_publish needs operator reconciliation, never
an automatic republication. The original instagram_posted.json is read, never rewritten.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import http.client
import ipaddress
import json
import os
import queue
import re
import shutil
import socket
import sqlite3
import ssl
import struct
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import requests

from .config import WORK_ROOT
from .social_caption import build_caption

API_VERSION = "v27.0"
GRAPH = f"https://graph.facebook.com/{API_VERSION}"
RUPLOAD = f"https://rupload.facebook.com/ig-api-upload/{API_VERSION}"
ORDER = ("KR", "JP", "AMERICAS", "EUROPE")
KINDS = ("cardnews", "reel")
INTERVAL = 3600
MAX_ATTEMPTS = 3
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_VIDEO_BYTES = 300_000_000
MAX_PNG_BYTES = 64 * 1024 * 1024
MAX_JPEG_BYTES = 8_000_000
MAX_PIXELS = 50_000_000
POLL_EVERY, POLL_MAX = 10, 60
PROCESS_SECONDS = 600
KST = ZoneInfo("Asia/Seoul")
STATES = ("queued", "blocked", "publishing", "posted", "uncertain", "failed")
HOST_FAILURES = ("hosting_unavailable", "hosting_content_mismatch", "hosting_response_invalid")


class PostError(RuntimeError):
    """Only fixed, secret-free reason codes may cross the publisher boundary."""


def settings(env=None, dotenv: Optional[Path] = None) -> dict:
    env = os.environ if env is None else env
    dotenv = WORK_ROOT / ".env" if dotenv is None else dotenv
    vals = {}
    if dotenv.is_file():
        for line in dotenv.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    def get(key):
        return env[key] if key in env else vals.get(key)
    return dict(user_id=get("IG_USER_ID"), token=get("IG_ACCESS_TOKEN"),
                live=get("ARTREND_IG_PUBLISH") == "1", media_base_url=get("ARTREND_IG_MEDIA_BASE_URL"))


def _configured(cfg: dict) -> dict:
    return dict(user_id=bool(cfg.get("user_id")), access_token=bool(cfg.get("token")),
                live=bool(cfg.get("live")), media_base_url=bool(cfg.get("media_base_url")))


def _credential_reason(cfg: dict) -> Optional[str]:
    if not cfg.get("live"):
        return "live_disabled"
    if not (cfg.get("user_id") and cfg.get("token")):
        return "credentials_missing"
    if not re.fullmatch(r"[0-9]{1,40}", str(cfg["user_id"])) or any(c in str(cfg["token"]) for c in "\r\n\0"):
        return "credentials_invalid"
    return None


def _inside(root: Path, relative) -> Path:
    """Reject traversal and symlinks, including symlinked source/output ancestors."""
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or "\\" in str(relative):
        raise PostError("path_not_confined")
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise PostError("path_not_confined")
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        raise PostError("path_not_confined") from None
    return path


def _name(value, suffix=None) -> str:
    if not isinstance(value, str) or not value or value in (".", "..") or "/" in value or "\\" in value or "\0" in value:
        raise PostError("metadata_invalid")
    if suffix and not value.lower().endswith(suffix):
        raise PostError("metadata_invalid")
    return value


def _read(path: Path, limit: int) -> bytes:
    try:
        before = path.stat()
        if not path.is_file() or not 0 < before.st_size <= limit:
            raise PostError("artifact_invalid")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        after = path.stat()
        if len(data) != before.st_size or (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise PostError("artifact_changed")
        return data
    except OSError:
        raise PostError("artifacts_missing") from None


def _fingerprint(path: Path) -> tuple:
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def _json(path: Path) -> dict:
    try:
        value = json.loads(_read(path, MAX_JSON_BYTES))
    except (ValueError, UnicodeError):
        raise PostError("metadata_invalid") from None
    if not isinstance(value, dict):
        raise PostError("metadata_invalid")
    return value


def _digest(path: Path, limit: int) -> dict:
    h, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(128 * 1024), b""):
            size += len(chunk)
            if size > limit:
                raise PostError("artifact_invalid")
            h.update(chunk)
    if not size:
        raise PostError("artifact_invalid")
    return dict(bytes=size, sha256=h.hexdigest())


def _write(path: Path, data: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _boxes(stream, start: int, end: int) -> list:
    result, offset = [], start
    while offset < end:
        if len(result) >= 10000 or end - offset < 8:
            raise PostError("video_invalid")
        stream.seek(offset)
        size, kind = struct.unpack(">I4s", stream.read(8))
        header = 8
        if size == 1:
            if end - offset < 16:
                raise PostError("video_invalid")
            size, header = struct.unpack(">Q", stream.read(8))[0], 16
        if size == 0:  # A last box may extend to EOF under ISO BMFF.
            size = end - offset
        if size < header or offset + size > end:
            raise PostError("video_invalid")
        result.append((kind, offset + header, offset + size))
        offset += size
    return result


def _video_valid(path: Path) -> None:
    """Check complete BMFF boxes, a timed movie/video track, and nonempty media data."""
    try:
        size = path.stat().st_size
        if not 32 <= size <= MAX_VIDEO_BYTES:
            raise PostError("video_invalid")
        with path.open("rb") as stream:
            boxes = _boxes(stream, 0, size)
            if not boxes or boxes[0][0] != b"ftyp" or boxes[0][2] - boxes[0][1] < 8:
                raise PostError("video_invalid")
            movies = [b for b in boxes if b[0] == b"moov"]
            if len(movies) != 1 or not any(b[0] == b"mdat" and b[2] > b[1] for b in boxes):
                raise PostError("video_invalid")
            children = _boxes(stream, movies[0][1], movies[0][2])
            timed, video = False, False
            for kind, begin, end in children:
                if kind == b"mvhd":
                    stream.seek(begin)
                    data = stream.read(min(40, end - begin))
                    if len(data) >= 20 and data[0] == 0:
                        scale, duration = struct.unpack(">II", data[12:20])
                        timed = scale > 0 and duration > 0
                    elif len(data) >= 32 and data[0] == 1:
                        scale, duration = struct.unpack(">IQ", data[20:32])
                        timed = scale > 0 and duration > 0
                if kind == b"trak":
                    for subkind, subbegin, subend in _boxes(stream, begin, end):
                        if subkind != b"mdia":
                            continue
                        for leaf, leafbegin, leafend in _boxes(stream, subbegin, subend):
                            if leaf == b"hdlr" and leafend - leafbegin >= 12:
                                stream.seek(leafbegin + 8)
                                video = video or stream.read(4) == b"vide"
            if not timed or not video:
                raise PostError("video_invalid")
    except (OSError, struct.error):
        raise PostError("video_invalid") from None


def _pillow():
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise PostError("pillow_unavailable") from None
    return Image, ImageOps


def _jpeg(source: bytes, target: Path, dimensions=None) -> tuple:
    import io
    Image, ImageOps = _pillow()
    try:
        with Image.open(io.BytesIO(source)) as original:
            if original.format != "PNG" or original.width * original.height > MAX_PIXELS:
                raise PostError("image_invalid")
            original.verify()
        with Image.open(io.BytesIO(source)) as original:
            original.load()
            image = ImageOps.exif_transpose(original)
            width, height = image.size
            if min(width, height) < 320 or not 0.8 <= width / height <= 1.91:
                raise PostError("image_aspect_invalid")
            if dimensions and (width, height) != dimensions:
                raise PostError("carousel_dimensions_inconsistent")
            rgb = Image.new("RGB", image.size, "white")
            if "A" in image.getbands():
                rgb.paste(image.convert("RGB"), mask=image.getchannel("A"))
            else:
                rgb.paste(image.convert("RGB"))
            if width > 1080:
                rgb = rgb.resize((1080, round(height * 1080 / width)), Image.Resampling.LANCZOS)
            rgb.save(target, format="JPEG", quality=90, optimize=True)
            with target.open("rb") as stream:
                os.fsync(stream.fileno())
            if target.stat().st_size > MAX_JPEG_BYTES:
                raise PostError("image_too_large")
            return width, height
    except PostError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise PostError("image_invalid") from None


def _key(date: str, edition: str, kind: str) -> str:
    return f"{date}/{edition}/{kind}"


def _caption_valid(caption) -> bool:
    return isinstance(caption, str) and bool(caption.strip()) and len(caption) <= 2200 and len(re.findall(r"#\S+", caption)) <= 5 and "\0" not in caption


def _snapshot(root: Path, date: str, edition: str, kind: str) -> str:
    key = _key(date, edition, kind)
    destination = _inside(root, f"outputs/instagram/{key}")
    if destination.exists():
        _load_snapshot(root, key)
        return f"outputs/instagram/{key}/manifest.json"
    source_root = "shorts" if kind == "reel" else "cardnews"
    meta_path = _inside(root, f"outputs/{source_root}/{date}/{edition}.json")
    try:
        meta_stat = _fingerprint(meta_path)
    except OSError:
        raise PostError("artifacts_missing") from None
    meta_bytes = _read(meta_path, MAX_JSON_BYTES)
    try:
        meta = json.loads(meta_bytes)
    except (ValueError, UnicodeError):
        raise PostError("metadata_invalid") from None
    if not isinstance(meta, dict) or meta.get("date") != date or meta.get("edition") != edition:
        raise PostError("metadata_invalid")
    try:
        caption = build_caption(meta)
    except Exception:
        raise PostError("caption_invalid") from None
    if not _caption_valid(caption):
        raise PostError("caption_invalid")
    if kind == "cardnews":
        names, slides = meta.get("files"), meta.get("slides")
        if meta.get("dir") != edition or not isinstance(names, list) or not 2 <= len(names) <= 10 or not isinstance(slides, list) or len(slides) != len(names):
            raise PostError("metadata_invalid")
        if not all(isinstance(s, dict) for s in slides) or slides[0].get("kind") != "cover" or slides[-1].get("kind") != "end":
            raise PostError("metadata_invalid")
        names = [_name(name, ".png") for name in names]
        if len(set(names)) != len(names):
            raise PostError("metadata_invalid")
        sources = [_inside(root, f"outputs/cardnews/{date}/{edition}/{name}") for name in names]
    else:
        sources = [_inside(root, f"outputs/shorts/{date}/{_name(meta.get('file'), '.mp4')}")]
    try:
        stats = [_fingerprint(p) for p in sources]
    except OSError:
        raise PostError("artifacts_missing") from None
    if any(s[2] > meta_stat[2] for s in stats):
        raise PostError("artifacts_in_progress")  # Generators finish by writing metadata last.
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{kind}-", dir=destination.parent) as staging:
        stage, files = Path(staging), []
        dimensions = None
        for index, source in enumerate(sources, 1):
            filename = "reel.mp4" if kind == "reel" else f"{index:02d}.jpg"
            target = stage / filename
            if kind == "reel":
                if not source.is_file() or not 0 < source.stat().st_size <= MAX_VIDEO_BYTES:
                    raise PostError("video_invalid")
                with source.open("rb") as incoming, target.open("xb") as outgoing:
                    copied = 0
                    for chunk in iter(lambda: incoming.read(128 * 1024), b""):
                        copied += len(chunk)
                        if copied > MAX_VIDEO_BYTES:
                            raise PostError("video_invalid")
                        outgoing.write(chunk)
                    outgoing.flush()
                    os.fsync(outgoing.fileno())
                _video_valid(target)
            else:
                dimensions = _jpeg(_read(source, MAX_PNG_BYTES), target, dimensions)
            files.append(dict(file=filename, **_digest(target, MAX_VIDEO_BYTES if kind == "reel" else MAX_JPEG_BYTES)))
        after = [_fingerprint(p) for p in sources]
        if after != stats or _fingerprint(meta_path) != meta_stat or _read(meta_path, MAX_JSON_BYTES) != meta_bytes:
            raise PostError("artifacts_in_progress")
        cap_bytes = caption.encode("utf-8")
        _write(stage / "caption.txt", cap_bytes)
        manifest = dict(schema=1, key=key, date=date, edition=edition, kind=kind, metadata=meta, files=files,
                        caption=dict(file="caption.txt", bytes=len(cap_bytes), sha256=hashlib.sha256(cap_bytes).hexdigest()))
        _write(stage / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"))
        descriptor = os.open(stage, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        # Rename a complete directory, never replace an existing snapshot.
        os.rename(stage, destination)
        descriptor = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    _load_snapshot(root, key)
    return f"outputs/instagram/{key}/manifest.json"


def _load_snapshot(root: Path, key: str) -> dict:
    directory = _inside(root, f"outputs/instagram/{key}")
    manifest = _json(_inside(root, f"outputs/instagram/{key}/manifest.json"))
    if manifest.get("schema") != 1 or manifest.get("key") != key or key != _key(manifest.get("date"), manifest.get("edition"), manifest.get("kind")):
        raise PostError("snapshot_invalid")
    kind, files = manifest["kind"], manifest.get("files")
    if kind not in KINDS or not isinstance(files, list) or not (len(files) == 1 if kind == "reel" else 2 <= len(files) <= 10):
        raise PostError("snapshot_invalid")
    cap = manifest.get("caption")
    if not isinstance(cap, dict) or cap.get("file") != "caption.txt":
        raise PostError("snapshot_invalid")
    cap_path = _inside(root, f"outputs/instagram/{key}/caption.txt")
    cap_bytes = _read(cap_path, 10000)
    try:
        caption = cap_bytes.decode("utf-8")
    except UnicodeError:
        raise PostError("snapshot_invalid") from None
    if not _caption_valid(caption) or _digest(cap_path, 10000) != {k: cap.get(k) for k in ("bytes", "sha256")}:
        raise PostError("snapshot_invalid")
    paths, dimensions = [], None
    for index, record in enumerate(files, 1):
        expected = "reel.mp4" if kind == "reel" else f"{index:02d}.jpg"
        if not isinstance(record, dict) or record.get("file") != expected:
            raise PostError("snapshot_invalid")
        path = _inside(root, f"outputs/instagram/{key}/{expected}")
        if _digest(path, MAX_VIDEO_BYTES if kind == "reel" else MAX_JPEG_BYTES) != {k: record.get(k) for k in ("bytes", "sha256")}:
            raise PostError("snapshot_invalid")
        if kind == "reel":
            _video_valid(path)
        else:
            Image, _ = _pillow()
            try:
                with Image.open(path) as image:
                    if image.format != "JPEG" or image.width * image.height > MAX_PIXELS or min(image.size) < 320 or not 0.8 <= image.width / image.height <= 1.91:
                        raise PostError("snapshot_invalid")
                    image.load()
                    if dimensions and image.size != dimensions:
                        raise PostError("snapshot_invalid")
                    dimensions = image.size
            except (OSError, ValueError, Image.DecompressionBombError):
                raise PostError("snapshot_invalid") from None
        paths.append(path)
    return dict(manifest=manifest, caption=caption, files=paths, directory=directory)


def _mirror(root: Path, key: str, snapshot: dict) -> None:
    for source, record in zip(snapshot["files"], snapshot["manifest"]["files"]):
        target = _inside(root, f"outputs/artrend-web/public/instagram/{key}/{source.name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if _digest(target, MAX_JPEG_BYTES) != {k: record[k] for k in ("bytes", "sha256")}:
                raise PostError("public_snapshot_mismatch")
        else:
            with tempfile.NamedTemporaryFile(prefix=".instagram-", dir=target.parent, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    with source.open("rb") as incoming:
                        shutil.copyfileobj(incoming, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                except BaseException:
                    temporary.unlink(missing_ok=True)
                    raise
            try:
                os.link(temporary, target)  # Exclusive: no replacement of hosted snapshots.
            finally:
                temporary.unlink(missing_ok=True)


def _hosting_base(value) -> str:
    try:
        parsed = urlsplit(value or "")
        host = parsed.hostname
        if parsed.scheme != "https" or not host or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.port not in (None, 443):
            raise ValueError
        if any(c in str(value) for c in "\r\n\0\\") or any(p in (".", "..") for p in parsed.path.split("/")):
            raise ValueError
        host = host.rstrip(".").lower()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if (address is not None and not address.is_global) or (address is None and (host == "localhost" or host.endswith((".localhost", ".local", ".internal")) or "." not in host)):
            raise ValueError
        return str(value).rstrip("/")
    except (ValueError, TypeError):
        raise PostError("hosting_url_invalid") from None


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Resolve once, connect only to a vetted public address, still verify TLS hostname."""
    def __init__(self, host: str, address: str, timeout: float):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        sock = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _resolve_host(host: str, resolver) -> list:
    results = queue.Queue(maxsize=1)

    def lookup():
        try:
            results.put(resolver(host, 443, type=socket.SOCK_STREAM))
        except Exception:
            results.put(None)

    # OS DNS lookup has no socket timeout. A daemon bounds this CLI's wait without
    # leaving a non-daemon executor that prevents process exit on resolver failure.
    threading.Thread(target=lookup, daemon=True).start()
    try:
        result = results.get(timeout=5)
    except queue.Empty:
        raise PostError("hosting_unavailable") from None
    if result is None:
        raise PostError("hosting_unavailable")
    return result


def _fetch_jpeg(url: str, record: dict, *, resolver=None, connection_factory=None, monotonic=time.monotonic) -> None:
    _hosting_base(url)
    parsed = urlsplit(url)
    resolver = socket.getaddrinfo if resolver is None else resolver
    connection_factory = _PinnedHTTPSConnection if connection_factory is None else connection_factory
    connection = None
    try:
        addresses = {item[4][0] for item in _resolve_host(parsed.hostname, resolver)}
        if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise PostError("hosting_url_invalid")
        connection = connection_factory(parsed.hostname, sorted(addresses)[0], 15)
        deadline = monotonic() + 30
        # This connection has no Graph session, cookies, proxy settings, or credentials.
        connection.request("GET", parsed.path or "/", headers={"Accept": "image/jpeg", "Accept-Encoding": "identity"})
        response = connection.getresponse()
        if response.status != 200 or response.getheader("Content-Type", "").split(";", 1)[0].lower() != "image/jpeg":
            raise PostError("hosting_response_invalid")  # No redirects are followed, even to public hosts.
        length = response.getheader("Content-Length")
        if length is not None and (not length.isdecimal() or int(length) != record["bytes"] or int(length) > MAX_JPEG_BYTES):
            raise PostError("hosting_content_mismatch")
        digest, size = hashlib.sha256(), 0
        while True:
            if monotonic() >= deadline:
                raise PostError("hosting_unavailable")
            chunk = response.read(64 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_JPEG_BYTES or size > record["bytes"]:
                raise PostError("hosting_content_mismatch")
            digest.update(chunk)
        if size != record["bytes"] or digest.hexdigest() != record["sha256"]:
            raise PostError("hosting_content_mismatch")
    except PostError:
        raise
    except (OSError, ValueError, http.client.HTTPException):
        raise PostError("hosting_unavailable") from None
    finally:
        if connection is not None:
            connection.close()


@contextlib.contextmanager
def _transaction(con):
    con.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        con.rollback()
        raise
    else:
        con.commit()


def _connect(root: Path, asof: dt.date) -> sqlite3.Connection:
    path = _inside(root, "work/auto/instagram_queue.sqlite3")
    con = sqlite3.connect(path, timeout=0, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA synchronous=FULL")
    if con.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
        con.close()
        raise PostError("queue_schema_unsupported")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS control (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), start_date TEXT NOT NULL,
            last_attempt REAL, account_id TEXT);
        CREATE TABLE IF NOT EXISTS queue (
            key TEXT PRIMARY KEY, date TEXT NOT NULL, edition TEXT NOT NULL, kind TEXT NOT NULL,
            edition_order INTEGER NOT NULL, kind_order INTEGER NOT NULL,
            status TEXT NOT NULL, reason TEXT, manifest TEXT, attempts INTEGER NOT NULL DEFAULT 0,
            next_try REAL NOT NULL DEFAULT 0, phase TEXT, container_id TEXT,
            child_ids TEXT NOT NULL DEFAULT '[]', media_id TEXT, permalink TEXT,
            created REAL NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY, queue_key TEXT NOT NULL, started REAL NOT NULL,
            status TEXT NOT NULL, phase TEXT, container_id TEXT, child_ids TEXT NOT NULL DEFAULT '[]',
            media_id TEXT, reason TEXT);
        PRAGMA user_version=1;
    """)
    con.execute("INSERT OR IGNORE INTO control(singleton,start_date) VALUES(1,?)", (asof.isoformat(),))
    return con


def _history(con, root: Path, now: float) -> None:
    path = _inside(root, "work/auto/instagram_posted.json")
    if not path.exists():
        return
    try:
        entries = json.loads(_read(path, 32 * 1024 * 1024))
    except (ValueError, UnicodeError):
        raise PostError("history_invalid") from None
    if not isinstance(entries, list):
        raise PostError("history_invalid")
    with _transaction(con):
        for item in entries:
            if not isinstance(item, dict) or item.get("status") != "posted":
                continue
            try:
                date = dt.date.fromisoformat(item["date"]).isoformat()
                edition = item["edition"]
                if edition not in ORDER:
                    continue
            except (ValueError, KeyError, TypeError):
                raise PostError("history_invalid") from None
            kind = "cardnews" if item.get("kind") == "cardnews" else "reel"
            key = _key(date, edition, kind)
            con.execute("""INSERT OR IGNORE INTO queue
                (key,date,edition,kind,edition_order,kind_order,status,reason,media_id,container_id,created,updated)
                VALUES(?,?,?,?,?,?,'posted','legacy_history',?,?,?,?)""",
                        (key, date, edition, kind, ORDER.index(edition), KINDS.index(kind),
                         item.get("media_id"), item.get("container_id"), now, now))
            con.execute("UPDATE queue SET status='posted',reason='legacy_history' WHERE key=?", (key,))
            try:
                stamp = dt.datetime.fromisoformat(item["at"])
                attempted = (stamp.replace(tzinfo=KST) if stamp.tzinfo is None else stamp).timestamp()
            except (ValueError, KeyError, TypeError):
                attempted = None
            if attempted is not None:
                con.execute("UPDATE control SET last_attempt=MAX(COALESCE(last_attempt,0),?) WHERE singleton=1", (attempted,))


def _discover(con, root: Path, asof: dt.date, now: float) -> None:
    start = con.execute("SELECT start_date FROM control WHERE singleton=1").fetchone()[0]
    dates = {asof.isoformat()}
    for kind in ("shorts", "cardnews"):
        source = _inside(root, f"outputs/{kind}")
        if source.is_dir():
            for directory in source.iterdir():
                try:
                    date = dt.date.fromisoformat(directory.name).isoformat()
                except ValueError:
                    continue
                if start <= date <= asof.isoformat():
                    dates.add(date)
    for date in sorted(dates):
        for edition in ORDER:
            for kind in KINDS:
                key = _key(date, edition, kind)
                row = con.execute("SELECT * FROM queue WHERE key=?", (key,)).fetchone()
                if row and (row["manifest"] or row["status"] in ("posted", "uncertain", "publishing") or row["attempts"]):
                    continue
                con.execute("""INSERT OR IGNORE INTO queue
                    (key,date,edition,kind,edition_order,kind_order,status,reason,created,updated)
                    VALUES(?,?,?,?,?,?,'blocked','artifacts_missing',?,?)""",
                            (key, date, edition, kind, ORDER.index(edition), KINDS.index(kind), now, now))
                try:
                    manifest = _snapshot(root, date, edition, kind)
                except PostError as error:
                    con.execute("UPDATE queue SET status='blocked',reason=?,updated=? WHERE key=?", (str(error), now, key))
                except (OSError, ValueError, TypeError):
                    con.execute("UPDATE queue SET status='blocked',reason='artifact_invalid',updated=? WHERE key=?", (now, key))
                else:
                    con.execute("UPDATE queue SET manifest=?,status='queued',reason=NULL,updated=? WHERE key=?", (manifest, now, key))


def _refresh(con, root: Path, cfg: dict, now: float) -> None:
    rows = con.execute("SELECT * FROM queue WHERE manifest IS NOT NULL AND status NOT IN ('posted','uncertain','publishing')").fetchall()
    for row in rows:
        reason = None
        try:
            snapshot = _load_snapshot(root, row["key"])
            if row["kind"] == "cardnews":
                _mirror(root, row["key"], snapshot)
                if not cfg.get("media_base_url"):
                    reason = "hosting_not_configured"
                else:
                    _hosting_base(cfg["media_base_url"])
        except PostError as error:
            reason = str(error)
        except (OSError, ValueError, TypeError, KeyError):
            reason = "snapshot_invalid"
        if reason:
            con.execute("UPDATE queue SET status='blocked',reason=?,updated=? WHERE key=?", (reason, now, row["key"]))
        elif row["attempts"] >= MAX_ATTEMPTS:
            con.execute("UPDATE queue SET status='failed',updated=? WHERE key=?", (now, row["key"]))
        elif row["status"] == "blocked" and row["reason"] not in HOST_FAILURES:
            con.execute("UPDATE queue SET status='queued',reason=NULL,updated=? WHERE key=?", (now, row["key"]))


def _counts(con) -> dict:
    counts = dict.fromkeys(STATES, 0)
    for row in con.execute("SELECT status,COUNT(*) AS count FROM queue GROUP BY status"):
        counts[row["status"]] = row["count"]
    return counts


def _result(con, cfg: dict, status: str, **extra) -> dict:
    return dict(status=status, counts=_counts(con), configured=_configured(cfg), **extra)


def _identifier(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,40}", value):
        raise PostError("graph_response_invalid")
    return value


class _Graph:
    def __init__(self, cfg: dict, session=None, sleep=time.sleep, monotonic=time.monotonic):
        self.cfg, self.sleep, self.clock = cfg, sleep, monotonic
        self.session = session or requests.Session()
        if session is None:
            self.session.trust_env = False
        self.owned = session is None
        self.deadline = monotonic() + PROCESS_SECONDS

    def close(self):
        if self.owned:
            self.session.close()

    def call(self, method: str, path: str, data=None, *, upload=False) -> dict:
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise PostError("processing_timeout")
        url = f"{RUPLOAD if upload else GRAPH}/{path}"
        headers = {"Authorization": f"{'OAuth' if upload else 'Bearer'} {self.cfg['token']}"}
        kwargs = dict(headers=headers, allow_redirects=False, timeout=(min(10, remaining), min(300 if upload else 30, remaining)))
        if upload:
            headers.update(offset="0", file_size=str(os.fstat(data.fileno()).st_size))
            kwargs["data"] = data
        elif data:
            kwargs["params" if method == "get" else "data"] = data
        try:
            response = getattr(self.session, method)(url, **kwargs)
            if not 200 <= response.status_code < 300:
                raise PostError("graph_request_rejected")
            body = response.json()
        except requests.RequestException:
            raise PostError("graph_network_error") from None
        except (ValueError, TypeError):
            raise PostError("graph_response_invalid") from None
        if not isinstance(body, dict) or "error" in body:
            raise PostError("graph_request_rejected")
        return body

    def account(self) -> None:
        body = self.call("get", str(self.cfg["user_id"]), dict(fields="id,username"))
        username = body.get("username")
        if body.get("id") != str(self.cfg["user_id"]) or not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9._]{1,30}", username):
            raise PostError("account_not_verified")

    def processed(self, container: str) -> None:
        for index in range(POLL_MAX):
            body = self.call("get", container, dict(fields="status_code"))
            code = body.get("status_code")
            if code == "FINISHED":
                return
            if code in ("ERROR", "EXPIRED"):
                raise PostError("processing_failed")
            if code not in ("IN_PROGRESS", "PUBLISHED"):
                raise PostError("processing_status_invalid")
            if code == "PUBLISHED":
                raise PostError("container_already_published")
            if index < POLL_MAX - 1:
                self.sleep(min(POLL_EVERY, max(0, self.deadline - self.clock())))
        raise PostError("processing_timeout")


def _publish(graph: _Graph, item, snapshot: dict, progress, cfg: dict, *, resolver=None, connection_factory=None) -> dict:
    user, caption = str(cfg["user_id"]), snapshot["caption"]
    if item["kind"] == "reel":
        created = graph.call("post", f"{user}/media", dict(media_type="REELS", upload_type="resumable", caption=caption, share_to_feed="true"))
        container = _identifier(created.get("id"))
        progress(container_id=container, phase="uploading")
        with snapshot["files"][0].open("rb") as stream:
            uploaded = graph.call("post", container, stream, upload=True)
        if uploaded.get("success") is not True:
            raise PostError("upload_refused")
    else:
        base = _hosting_base(cfg.get("media_base_url"))
        records = snapshot["manifest"]["files"]
        urls = [f"{base}/instagram/{quote(item['key'], safe='/')}/{record['file']}" for record in records]
        for url, record in zip(urls, records):
            if graph.clock() >= graph.deadline:
                raise PostError("processing_timeout")
            _fetch_jpeg(url, record, resolver=resolver, connection_factory=connection_factory, monotonic=graph.clock)
        children = []
        for url in urls:
            child = _identifier(graph.call("post", f"{user}/media", dict(image_url=url, is_carousel_item="true")).get("id"))
            children.append(child)
            progress(child_ids=json.dumps(children), phase="creating_children")
            graph.processed(child)
        container = _identifier(graph.call("post", f"{user}/media", dict(media_type="CAROUSEL", children=",".join(children), caption=caption)).get("id"))
        progress(container_id=container, phase="processing")
    graph.processed(container)
    # Persist intent BEFORE dispatch: any failure from here is ambiguous, including a lost response.
    progress(phase="publish_requested")
    media = _identifier(graph.call("post", f"{user}/media_publish", dict(creation_id=container)).get("id"))
    progress(status="posted", phase="published", media_id=media)
    result = dict(container_id=container, media_id=media)
    try:
        link = graph.call("get", media, dict(fields="permalink")).get("permalink")
        parsed = urlsplit(link) if isinstance(link, str) else None
        if parsed and parsed.scheme == "https" and parsed.hostname in ("www.instagram.com", "instagram.com") and not parsed.query and not parsed.username and cfg["token"] not in link:
            result["permalink"] = link
            progress(permalink=link)
        else:
            result["reason"] = "permalink_unavailable"
    except PostError:
        result["reason"] = "permalink_unavailable"
    if result.get("reason"):
        progress(reason=result["reason"])
    return result


def _attempt(con, root: Path, cfg: dict, item, now: float, *, session=None, sleep=time.sleep,
             monotonic=time.monotonic, resolver=None, connection_factory=None) -> dict:
    started = monotonic()
    with _transaction(con):
        control = con.execute("SELECT * FROM control WHERE singleton=1").fetchone()
        if control["account_id"] and control["account_id"] != str(cfg["user_id"]):
            return _result(con, cfg, "blocked", reason="configured_account_changed")
        if control["last_attempt"] is not None and now < control["last_attempt"] + INTERVAL:
            return _result(con, cfg, "waiting", reason="hourly_limit", retry_after=max(1, int(control["last_attempt"] + INTERVAL - now)))
        con.execute("UPDATE control SET last_attempt=? WHERE singleton=1", (now,))
        con.execute("""UPDATE queue SET status='publishing',phase='reserved',reason=NULL,attempts=attempts+1,
            container_id=NULL,child_ids='[]',media_id=NULL,permalink=NULL,updated=? WHERE key=?""", (now, item["key"]))
        attempt_id = con.execute("INSERT INTO attempts(queue_key,started,status,phase) VALUES(?,?,'publishing','reserved')", (item["key"], now)).lastrowid

    def progress(**fields):
        fields["updated"] = now + max(0, monotonic() - started)
        with _transaction(con):
            con.execute("UPDATE control SET last_attempt=MAX(last_attempt,?) WHERE singleton=1", (fields["updated"],))
            con.execute("UPDATE queue SET " + ",".join(f"{key}=?" for key in fields) + " WHERE key=?", (*fields.values(), item["key"]))
            recorded = {key: value for key, value in fields.items() if key not in ("updated", "permalink", "next_try")}
            if recorded:
                con.execute("UPDATE attempts SET " + ",".join(f"{key}=?" for key in recorded) + " WHERE id=?", (*recorded.values(), attempt_id))

    graph = _Graph(cfg, session=session, sleep=sleep, monotonic=monotonic)
    identity = dict(key=item["key"], date=item["date"], edition=item["edition"], kind=item["kind"])
    try:
        graph.account()
        con.execute("UPDATE control SET account_id=? WHERE singleton=1", (str(cfg["user_id"]),))
        snapshot = _load_snapshot(root, item["key"])
        out = _publish(graph, item, snapshot, progress, cfg, resolver=resolver, connection_factory=connection_factory)
        return _result(con, cfg, "posted", **identity, **out)
    except (PostError, OSError, ValueError, TypeError, KeyError) as error:
        row = con.execute("SELECT * FROM queue WHERE key=?", (item["key"],)).fetchone()
        # A confirmed media id is authoritative, even if subsequent persistence/link lookup failed.
        if row["media_id"]:
            progress(status="posted", reason="permalink_unavailable")
            return _result(con, cfg, "posted", **identity, media_id=row["media_id"], reason="permalink_unavailable")
        reason = str(error) if isinstance(error, PostError) else "local_io_error"
        uncertain = row["phase"] == "publish_requested" or reason == "container_already_published"
        state = "uncertain" if uncertain else "blocked" if reason in HOST_FAILURES or reason == "hosting_url_invalid" else "failed"
        progress(status=state, reason="publish_outcome_unknown" if uncertain else reason, next_try=now + INTERVAL)
        return _result(con, cfg, state, **identity, reason="publish_outcome_unknown" if uncertain else reason)
    finally:
        graph.close()
        con.execute("UPDATE control SET last_attempt=MAX(last_attempt,?) WHERE singleton=1", (now + max(0, monotonic() - started),))


def run(asof: Optional[dt.date] = None, dry: bool = False, *, root: Optional[Path] = None,
        now: Optional[float] = None, cfg: Optional[dict] = None, session=None, sleep=time.sleep,
        monotonic=time.monotonic, resolver=None, connection_factory=None) -> dict:
    """Discover/snapshot all dates since first use; attempt at most one eligible item.

    root/now/cfg/session/transport injection keeps unit tests entirely offline. Dry runs
    discover but never reserve an hourly slot, verify an account, or issue HTTP requests.
    """
    root = (WORK_ROOT if root is None else Path(root)).resolve()
    now = time.time() if now is None else now
    began = monotonic()
    asof = dt.datetime.fromtimestamp(now, KST).date() if asof is None else asof
    cfg = settings(dotenv=root / ".env") if cfg is None else cfg
    con = None
    try:
        auto = _inside(root, "work/auto")
        auto.mkdir(parents=True, exist_ok=True)
        with _inside(root, "work/auto/instagram_queue.lock").open("a+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return dict(status="waiting", reason="queue_locked", counts={}, configured=_configured(cfg))
            con = _connect(root, asof)
            with _transaction(con):
                interrupted = con.execute("SELECT 1 FROM queue WHERE status='publishing' LIMIT 1").fetchone()
                if interrupted and not dry:
                    con.execute("UPDATE control SET last_attempt=MAX(COALESCE(last_attempt,0),?) WHERE singleton=1", (now,))
                    con.execute("UPDATE queue SET status='uncertain',reason='interrupted_attempt',updated=? WHERE status='publishing'", (now,))
                    con.execute("UPDATE attempts SET status='uncertain',reason='interrupted_attempt' WHERE status='publishing'")
            _history(con, root, now)
            _discover(con, root, asof, now)
            _refresh(con, root, cfg, now)
            if dry:
                counts = _counts(con)
                return _result(con, cfg, "queued" if counts["queued"] else "blocked", dry_run=True)
            missing = _credential_reason(cfg)
            if missing:
                return _result(con, cfg, "blocked", reason=missing)
            candidates = con.execute("""SELECT * FROM queue WHERE date<=? AND attempts<? AND next_try<=?
                AND (status IN ('queued','failed') OR (status='blocked' AND reason IN (?,?,?)))
                ORDER BY date,attempts,edition_order,kind_order LIMIT 1""",
                                     (asof.isoformat(), MAX_ATTEMPTS, now, *HOST_FAILURES)).fetchone()
            if candidates:
                attempt_now = now + max(0, monotonic() - began)
                return _attempt(con, root, cfg, candidates, attempt_now, session=session, sleep=sleep,
                                monotonic=monotonic, resolver=resolver, connection_factory=connection_factory)
            delayed = con.execute("""SELECT MIN(next_try) FROM queue WHERE date<=? AND attempts<? AND next_try>?
                AND (status IN ('queued','failed') OR (status='blocked' AND reason IN (?,?,?)))""",
                                  (asof.isoformat(), MAX_ATTEMPTS, now, *HOST_FAILURES)).fetchone()[0]
            if delayed is not None:
                return _result(con, cfg, "waiting", reason="retry_delay", retry_after=max(1, int(delayed - now)))
            counts = _counts(con)
            state = "uncertain" if counts["uncertain"] else "waiting" if counts["queued"] else "blocked" if counts["blocked"] else "failed" if counts["failed"] else "waiting"
            return _result(con, cfg, state, reason="no_ready_item")
    except PostError as error:
        return dict(status="blocked", reason=str(error), counts=_counts(con) if con else {}, configured=_configured(cfg))
    except (OSError, sqlite3.Error, ValueError):
        return dict(status="failed", reason="queue_unavailable", counts={}, configured=_configured(cfg))
    finally:
        if con is not None:
            con.close()


def check(*, root: Optional[Path] = None, cfg: Optional[dict] = None, session=None) -> dict:
    """Explicit GET-only account verification; does not enable publishing or claim a slot."""
    root = WORK_ROOT if root is None else Path(root)
    cfg = settings(dotenv=root / ".env") if cfg is None else cfg
    out = dict(ok=False, status="blocked", configured=_configured(cfg))
    missing = _credential_reason(dict(cfg, live=True))
    if missing:
        return dict(out, reason=missing)
    graph = _Graph(cfg, session=session)
    try:
        graph.account()
        return dict(out, ok=True, status="queued", account_verified=True)
    except PostError as error:
        return dict(out, status="failed", reason=str(error))
    finally:
        graph.close()


def status(*, root: Optional[Path] = None, cfg: Optional[dict] = None) -> dict:
    """Read-only, offline queue inspection, including IDs needed for reconciliation."""
    root = (WORK_ROOT if root is None else Path(root)).resolve()
    cfg = settings(dotenv=root / ".env") if cfg is None else cfg
    con = None
    try:
        path = _inside(root, "work/auto/instagram_queue.sqlite3")
        if not path.exists():
            return dict(status="waiting", counts=dict.fromkeys(STATES, 0), configured=_configured(cfg), items=[])
        con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
        con.row_factory = sqlite3.Row
        items = [dict(row) for row in con.execute("""SELECT key,date,edition,kind,status,reason,attempts,phase,
            container_id,child_ids,media_id,permalink FROM queue ORDER BY date,edition_order,kind_order""")]
        for item in items:
            item["child_ids"] = json.loads(item["child_ids"])
        counts = _counts(con)
        state = "uncertain" if counts["uncertain"] else "queued" if counts["queued"] else "blocked" if counts["blocked"] else "failed" if counts["failed"] else "waiting"
        return _result(con, cfg, state, items=items)
    except (OSError, sqlite3.Error, ValueError, PostError):
        return dict(status="failed", reason="queue_unavailable", counts={}, configured=_configured(cfg))
    finally:
        if con is not None:
            con.close()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="discover Instagram carousels/Reels and publish at most one per hour")
    ap.add_argument("--asof", type=dt.date.fromisoformat, default=None, help="discovery cutoff; defaults to the Asia/Seoul date")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="offline discovery/snapshots only; never reserves a posting slot")
    mode.add_argument("--check", action="store_true", help="explicit GET-only account verification, even when publishing is disabled")
    mode.add_argument("--status", action="store_true", help="offline queue states and reconciliation IDs")
    args = ap.parse_args(argv)
    out = check() if args.check else status() if args.status else run(args.asof, args.dry_run)
    print(json.dumps(out, ensure_ascii=False))
    if (args.check and not out.get("ok")) or out["status"] in ("failed", "uncertain"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
