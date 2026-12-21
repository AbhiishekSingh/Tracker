"""Screenshots and videos attached to task notes.

Uploads stream straight to disk with a size limit. The file type is decided from the file's first bytes,
not from its name. Videos are compressed in the background to H.264 MP4 with the shorter side at most
720 px (usually 5-10x smaller), one at a time and at low priority so the server stays responsive.
"""
import logging
import queue
import secrets
import shutil
import subprocess
import threading
from pathlib import Path

from sqlalchemy import select

from .config import MAX_UPLOAD_MB, MIN_FREE_GB, UPLOAD_DIR
from .db import Attachment, SessionLocal
from .events import bus
from .store import now_stamp

log = logging.getLogger("q1.media")
MAX_BYTES = MAX_UPLOAD_MB * 1024 * 1024
FFMPEG = shutil.which("ffmpeg")
# Shorter side at most 720 px, even dimensions, keep aspect ratio (works for portrait phone recordings too).
VF = ("scale='if(gt(iw,ih),-2,trunc(min(720,iw)/2)*2)':'if(gt(iw,ih),trunc(min(720,ih)/2)*2,-2)'")


class UploadError(ValueError):
    def __init__(self, msg: str, code: int = 422):
        super().__init__(msg)
        self.code = code


def sniff(head: bytes) -> tuple[str, str, str] | None:
    """(kind, mime, extension) from the first bytes, or None if not an allowed image or video."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png", ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg", ".jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image", "image/gif", ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image", "image/webp", ".webp"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"heis"):
            return None  # HEIC photos: browsers cannot show them
        if brand == b"qt  ":
            return "video", "video/quicktime", ".mov"
        return "video", "video/mp4", ".mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video", "video/webm", ".webm"
    return None


def ensure_dir():
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def free_bytes() -> int:
    ensure_dir()
    return shutil.disk_usage(UPLOAD_DIR).free


async def save_stream(stream, declared: int | None, name: str, note_id: int, task_id: str, who: str, who_id) -> dict:
    """Write an upload to disk and record it. Raises UploadError on bad type, size or low disk."""
    if declared is not None and declared > MAX_BYTES:
        raise UploadError(f"That file is larger than {MAX_UPLOAD_MB} MB", 413)
    need = (declared or 0) + int(MIN_FREE_GB * 1024**3)
    if free_bytes() < need:
        raise UploadError("The server is low on disk space, so uploads are paused. Ask the admin to free some space.", 507)
    aid = secrets.token_hex(12)
    part = UPLOAD_DIR / f".{aid}.part"
    size, head = 0, b""
    try:
        with open(part, "wb") as f:
            async for chunk in stream:
                if not chunk:
                    continue
                if len(head) < 16:
                    head += chunk[: 16 - len(head)]
                    if len(head) >= 16 and sniff(head) is None:
                        raise UploadError("Only screenshots (PNG, JPG, GIF, WebP) and videos (MP4, MOV, WebM) can be attached")
                size += len(chunk)
                if size > MAX_BYTES:
                    raise UploadError(f"That file is larger than {MAX_UPLOAD_MB} MB", 413)
                f.write(chunk)
        t = sniff(head)
        if size == 0 or t is None:
            raise UploadError("Only screenshots (PNG, JPG, GIF, WebP) and videos (MP4, MOV, WebM) can be attached")
        kind, mime, ext = t
        final = f"{aid}{ext}"
        part.rename(UPLOAD_DIR / final)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    clean_name = "".join(c for c in (name or "file")[:150] if c.isprintable() and c not in '\\/"') or "file"
    with SessionLocal() as s:
        a = Attachment(id=aid, note_id=note_id, task_id=task_id, name=clean_name, kind=kind, mime=mime, size=size,
                       original_size=size, path=final, status="processing" if kind == "video" else "ready",
                       who=who, who_id=who_id, at=now_stamp())
        s.add(a)
        s.commit()
        out = {"id": a.id, "name": a.name, "kind": kind, "mime": mime, "size": size, "status": a.status}
    if kind == "video":
        _jobs.put(aid)
    bus.publish({"t": "notes", "task": task_id})
    return out


# ---------- background video compression ----------
_jobs: "queue.Queue[str]" = queue.Queue()
_started = False


def compress(aid: str):
    with SessionLocal() as s:
        a = s.get(Attachment, aid)
        if not a or a.status != "processing":
            return
        src, task_id, orig_mime = UPLOAD_DIR / a.path, a.task_id, a.mime
    new_path, new_size, new_mime = None, None, None
    if FFMPEG and src.exists():
        out = UPLOAD_DIR / f".{aid}.c.mp4"
        cmd = ["nice", "-n", "10", FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vf", VF,
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p", "-threads", "2",
               "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(out)]
        if not shutil.which("nice"):
            cmd = cmd[3:]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=3600)
            if r.returncode == 0 and out.exists() and out.stat().st_size > 0:
                keep_original = orig_mime == "video/mp4" and out.stat().st_size >= src.stat().st_size
                if keep_original:
                    out.unlink(missing_ok=True)
                else:
                    final = UPLOAD_DIR / f"{aid}.mp4"
                    out.replace(final)
                    if src != final:
                        src.unlink(missing_ok=True)
                    new_path, new_size, new_mime = final.name, final.stat().st_size, "video/mp4"
            else:
                log.warning("ffmpeg failed for %s: %s", aid, r.stderr[-500:])
                out.unlink(missing_ok=True)
        except Exception as e:  # keep the original if compression fails
            log.warning("compression error for %s: %s", aid, e)
            out.unlink(missing_ok=True)
    with SessionLocal() as s:
        a = s.get(Attachment, aid)
        if not a:
            return
        if new_path:
            a.path, a.size, a.mime = new_path, new_size, new_mime
        a.status = "ready"
        s.commit()
    bus.publish({"t": "notes", "task": task_id})


def _worker():
    while True:
        aid = _jobs.get()
        try:
            compress(aid)
        except Exception as e:
            log.exception("video job %s: %s", aid, e)


def start_worker():
    """Start the single compression thread and pick up videos left half-done by a restart."""
    global _started
    if _started:
        return
    _started = True
    ensure_dir()
    for p in UPLOAD_DIR.glob(".*.part"):
        p.unlink(missing_ok=True)
    threading.Thread(target=_worker, name="video-compress", daemon=True).start()
    with SessionLocal() as s:
        for a in s.scalars(select(Attachment).where(Attachment.status == "processing")).all():
            _jobs.put(a.id)


def file_path(a: Attachment) -> Path:
    p = (UPLOAD_DIR / a.path).resolve()
    if p.parent != UPLOAD_DIR.resolve():
        raise UploadError("Bad file path", 404)
    return p
