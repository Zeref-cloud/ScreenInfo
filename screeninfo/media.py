"""Media library. Everything uploaded is turned into a format every TV brand plays:
JPEG for pictures, H.264/AAC MP4 (fast start) for video."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .store import Store, new_id

log = logging.getLogger("screeninfo.media")

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()  # iPhone photos
except Exception:  # optional
    log.info("HEIC support not available")

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".avif"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".wmv", ".mpg", ".mpeg", ".ts", ".3gp", ".flv", ".gif"}
MIME = {".jpg": "image/jpeg", ".mp4": "video/mp4"}
NO_WINDOW = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
Image.MAX_IMAGE_PIXELS = 200_000_000


def ffmpeg_path() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _ff(args: list[str], timeout: int = 4 * 3600) -> subprocess.CompletedProcess:
    exe = ffmpeg_path()
    if not exe:
        raise RuntimeError("ffmpeg is missing. Run start.bat again to reinstall it.")
    return subprocess.run([exe, "-hide_banner", "-nostdin", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, **NO_WINDOW)


def probe(path: Path) -> dict:
    """Read codecs and duration from ffmpeg's own report (no ffprobe needed)."""
    err = _ff(["-i", str(path)], 60).stderr
    info: dict = {"duration": 0.0, "v": None, "a": None, "pix": "", "w": 0, "h": 0, "container": ""}
    if m := re.search(r"Input #0, ([^ ]+), from", err):
        info["container"] = m[1]
    if m := re.search(r"Duration: (\d+):(\d+):([\d.]+)", err):
        info["duration"] = round(int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), 2)
    if m := re.search(r"Stream #\S+.*?Video: (\w+)[^\n]*", err):
        info["v"] = m[1]
        line = m[0]
        info["pix"] = "yuv420p" if re.search(r"yuvj?420p[(, ]", line) else "other"
        if s := re.search(r"[ ,](\d{2,5})x(\d{2,5})[ ,\[]", line):
            info["w"], info["h"] = int(s[1]), int(s[2])
    if m := re.search(r"Stream #\S+.*?Audio: (\w+)", err):
        info["a"] = m[1]
    return info


def is_tv_safe(info: dict) -> bool:
    return ("mp4" in info["container"] and info["v"] == "h264" and info["pix"] == "yuv420p"
            and info["a"] in (None, "aac") and max(info["w"], info["h"]) <= 1920)


def _font(size: int, bold: bool = True):
    for name in (("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf") if bold else ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf")):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _wrap(draw, text: str, font, width: int) -> str:
    lines = []
    for para in text.splitlines() or [""]:
        line = ""
        for word in para.split(" "):
            trial = f"{line} {word}".strip()
            if line and draw.textlength(trial, font=font) > width:
                lines.append(line)
                line = word
            else:
                line = trial
        lines.append(line)
    return "\n".join(lines)


def render_message(path: Path, title: str, text: str, bg: str, fg: str) -> None:
    """Draw an announcement as a 1080p picture, so it shows on any TV, Roku and Cast included."""
    img = Image.new("RGB", (1920, 1080), bg)
    d = ImageDraw.Draw(img)
    width, y_space = 1600, 860
    for size in range(130, 30, -6):
        tf, bf = _font(size), _font(int(size * 0.62), bold=False)
        t = _wrap(d, title, tf, width) if title else ""
        b = _wrap(d, text, bf, width) if text else ""
        tb = d.multiline_textbbox((0, 0), t, font=tf, spacing=size * 0.2) if t else (0, 0, 0, 0)
        bb = d.multiline_textbbox((0, 0), b, font=bf, spacing=size * 0.22) if b else (0, 0, 0, 0)
        gap = size * 0.6 if t and b else 0
        total = tb[3] + gap + bb[3]
        if total <= y_space and max(tb[2], bb[2]) <= width:
            break
    y = (1080 - total) / 2
    if t:
        d.multiline_text((160, y), t, font=tf, fill=fg, spacing=size * 0.2)
    if b:
        d.multiline_text((160, y + tb[3] + gap), b, font=bf, fill=fg, spacing=size * 0.22)
    img.save(path, "JPEG", quality=92)


class Library:
    def __init__(self, store: Store, changed):
        self.store = store
        self.changed = changed
        self._queue = asyncio.Semaphore(1)  # one conversion at a time
        self._tasks: set[asyncio.Task] = set()
        for m in store["media"].values():  # interrupted by a shutdown
            if m["status"] == "converting":
                src = self._find_source(m["id"])
                if src:
                    self._spawn(self._process(m["id"], src))
                else:
                    m.update(status="error", error="Conversion was interrupted. Upload it again.")

    def _spawn(self, coro) -> None:
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def _find_source(self, mid: str) -> Path | None:
        return next(iter(self.store.media_dir.glob(f"{mid}.src*")), None)

    def file(self, mid: str, variant: str = "") -> Path | None:
        m = self.store["media"].get(mid)
        if not m:
            return None
        name = {"": m["file"], "thumb": f"{mid}.thumb.jpg", "clip": f"{mid}.clip.mp4"}.get(variant)
        p = self.store.media_dir / name if name else None
        return p if p and p.exists() else None

    def add(self, src: Path, filename: str) -> dict:
        """Register an uploaded file already saved at <media_dir>/<id>.src<ext>."""
        mid = src.name.split(".")[0]
        kind = "image" if src.suffix.lower() in IMAGE_EXT else "video"
        item = {"id": mid, "name": Path(filename).stem[:120] or "Untitled", "kind": kind,
                "file": mid + (".jpg" if kind == "image" else ".mp4"), "status": "converting",
                "duration": 0, "size": 0, "w": 0, "h": 0, "error": "", "added": time.time()}
        self.store["media"][mid] = item
        self.store.save()
        self._spawn(self._process(mid, src))
        return item

    async def _process(self, mid: str, src: Path) -> None:
        item = self.store["media"][mid]
        async with self._queue:
            try:
                fn = self._image if item["kind"] == "image" else self._video
                await asyncio.to_thread(fn, item, src)
                item["status"] = "ready"
            except Exception as e:
                log.warning("convert %s failed: %s", item["name"], e)
                item.update(status="error", error=str(e)[:300] or "This file could not be read.")
            finally:
                src.unlink(missing_ok=True)
        if mid not in self.store["media"]:  # deleted while converting
            self._unlink(mid)
        self.store.save()
        self.changed()

    def _image(self, item: dict, src: Path) -> None:
        out = self.store.media_dir / item["file"]
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                rgba = im.convert("RGBA")
                im = Image.new("RGB", rgba.size, "black")
                im.paste(rgba, mask=rgba.getchannel("A"))
            else:
                im = im.convert("RGB")
            im.thumbnail((3840, 2160), Image.LANCZOS)
            im.save(out, "JPEG", quality=90)  # baseline: some TVs reject progressive JPEG
            item["w"], item["h"] = im.size
            im.thumbnail((480, 270))
            im.save(self.store.media_dir / f"{item['id']}.thumb.jpg", "JPEG", quality=80)
        item["size"] = out.stat().st_size

    def _video(self, item: dict, src: Path) -> None:
        out = self.store.media_dir / item["file"]
        info = probe(src)
        if not info["v"]:
            raise RuntimeError("No picture found in this video file.")
        if is_tv_safe(info):
            r = _ff(["-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                     "-movflags", "+faststart", str(out)])
        else:
            vf = ("scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease,"
                  "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p")
            r = _ff(["-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf, "-c:v", "libx264",
                     "-preset", "veryfast", "-crf", "21", "-profile:v", "high", "-level", "4.1",
                     "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-movflags", "+faststart", str(out)])
        if r.returncode or not out.exists():
            raise RuntimeError("Conversion failed: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1])
        info = probe(out)
        item.update(duration=info["duration"], w=info["w"], h=info["h"], size=out.stat().st_size)
        at = min(2.0, info["duration"] / 3)
        _ff(["-y", "-ss", f"{at:.2f}", "-i", str(out), "-frames:v", "1", "-vf", "scale=480:-2",
             str(self.store.media_dir / f"{item['id']}.thumb.jpg")], 120)

    async def clip(self, mid: str) -> Path | None:
        """A picture as a short video, for TVs that can only be sent video (Roku)."""
        if p := self.file(mid, "clip"):
            return p
        src = self.file(mid)
        if not src:
            return None
        out = self.store.media_dir / f"{mid}.clip.mp4"
        tmp = out.with_suffix(".part.mp4")
        vf = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,format=yuv420p"
        async with self._queue:
            if out.exists():
                return out
            # Encode ten seconds once, then repeat it without re-encoding to make ten minutes.
            seg = out.with_suffix(".seg.mp4")
            r = await asyncio.to_thread(_ff, [
                "-y", "-loop", "1", "-framerate", "5", "-i", str(src), "-f", "lavfi", "-i",
                "anullsrc=r=44100:cl=stereo", "-t", "10", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
                "-tune", "stillimage", "-g", "25", "-c:a", "aac", "-b:a", "32k", str(seg)])
            if not r.returncode:
                r = await asyncio.to_thread(_ff, ["-y", "-stream_loop", "59", "-i", str(seg), "-c", "copy",
                                                  "-movflags", "+faststart", str(tmp)])
            seg.unlink(missing_ok=True)
            if r.returncode:
                tmp.unlink(missing_ok=True)
                return None
            tmp.replace(out)
        return out

    def add_message(self, name: str, title: str, text: str, bg: str, fg: str, mid: str | None = None) -> dict:
        old = self.store["media"].get(mid) if mid else None
        # A new id on every edit: TVs cache by address.
        nid = new_id(16)
        render_message(self.store.media_dir / f"{nid}.jpg", title, text, bg, fg)
        with Image.open(self.store.media_dir / f"{nid}.jpg") as im:
            im.thumbnail((480, 270))
            im.save(self.store.media_dir / f"{nid}.thumb.jpg", "JPEG", quality=80)
        item = {"id": nid, "name": (name or title or text or "Message")[:120], "kind": "image", "file": f"{nid}.jpg",
                "status": "ready", "duration": 0, "w": 1920, "h": 1080, "error": "", "added": time.time(),
                "size": (self.store.media_dir / f"{nid}.jpg").stat().st_size,
                "message": {"title": title, "text": text, "bg": bg, "fg": fg}}
        self.store["media"][nid] = item
        if old:
            for pl in self.store["playlists"].values():
                for it in pl["items"]:
                    if it.get("media") == mid:
                        it["media"] = nid
            self.delete(mid)
        self.store.save()
        return item

    def delete(self, mid: str) -> None:
        self.store["media"].pop(mid, None)
        for pl in self.store["playlists"].values():
            pl["items"] = [i for i in pl["items"] if i.get("media") != mid]
        self._unlink(mid)
        self.store.save()

    def _unlink(self, mid: str) -> None:
        for p in self.store.media_dir.glob(f"{mid}.*"):
            try:
                p.unlink()
            except OSError:  # a TV is still streaming it (Windows locks the file)
                log.info("could not remove %s yet", p.name)
