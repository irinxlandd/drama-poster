#!/usr/bin/env python3
"""โพสต์ตอนที่ทำเสร็จแล้วลง YouTube Shorts, Instagram Reels และ Facebook Page Reels

ใช้:
    publish/.venv/bin/python publish/publish.py <โฟลเดอร์ตอน> [--only yt|ig|fb ...] [--dry-run] [--yes]

อ่านจากโฟลเดอร์ตอน:
    <slug>.mp4        วิดีโอ 9:16
    caption.txt       แคปชันรูปแบบของช่อง (บรรทัดแรก = ฮุก, บรรทัดท้าย = แฮชแท็ก)
    cover/cover.png   (ใช้เป็นปก IG Reel; YouTube/Facebook ยังไม่ส่ง)

เขียนผลลง <โฟลเดอร์ตอน>/posted.json เพื่อกันโพสต์ซ้ำ
คีย์ทั้งหมดอยู่ใน publish/.env และ publish/secrets/ (อย่าแชร์ไฟล์เหล่านี้)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SECRETS = HERE / "secrets"
GRAPH = "https://graph.facebook.com/v21.0"


# ---------------------------------------------------------------- helpers
def load_env() -> None:
    env = HERE / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def find_episode(folder: Path) -> dict:
    folder = folder.resolve()
    if not folder.is_dir():
        sys.exit(f"ไม่พบโฟลเดอร์ {folder}")
    mp4 = folder / f"{folder.name}.mp4"
    if not mp4.exists():
        sys.exit(f"ไม่พบ {mp4.name} ในโฟลเดอร์ตอน (ต้องชื่อเดียวกับโฟลเดอร์)")
    cap = folder / "caption.txt"
    if not cap.exists():
        sys.exit("ไม่พบ caption.txt")
    caption = cap.read_text(encoding="utf-8").strip()
    cover = folder / "cover" / "cover.png"
    return {"folder": folder, "mp4": mp4, "caption": caption,
            "cover": cover if cover.exists() else None}


def hashtags(caption: str) -> list[str]:
    return re.findall(r"#([^\s#]+)", caption)


def yt_title(caption: str) -> str:
    first = next((l.strip() for l in caption.splitlines() if l.strip()), "")
    first = re.sub(r"#\S+", "", first).strip()
    suffix = " #Shorts"
    limit = 100 - len(suffix)
    if len(first) > limit:
        first = first[: limit - 1].rstrip() + "…"
    # YouTube ไม่รับ < > ในชื่อ
    return first.replace("<", "").replace(">", "") + suffix


def yt_description(caption: str) -> str:
    desc = caption if "#shorts" in caption.lower() else caption + " #Shorts"
    return desc.replace("<", "").replace(">", "")[:5000]


def ig_caption(caption: str) -> str:
    # IG: สูงสุด 2,200 ตัวอักษร และ 30 แฮชแท็ก
    tags = hashtags(caption)
    if len(tags) > 30:
        for t in tags[30:]:
            caption = caption.replace("#" + t, "", 1)
    return caption[:2200]


def load_posted(folder: Path) -> dict:
    p = folder / "posted.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_posted(folder: Path, data: dict) -> None:
    (folder / "posted.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def is_live(rec: dict) -> bool:
    """ขึ้นจริงแล้วหรือยัง (รายการที่ตั้งเวลาไว้ล่วงหน้ามี scheduled เป็นเวลาไทย)"""
    s = rec.get("scheduled")
    if rec.get("via") == "github" and not rec.get("url"):
        return False   # Instagram: เลยเวลาไม่ได้แปลว่าลงแล้ว ต้องมีลิงก์จริง
    return not s or datetime.fromisoformat(s) <= datetime.now()


def parse_at(text: str) -> datetime:
    try:
        at = datetime.strptime(text, "%Y-%m-%d %H:%M")
    except ValueError:
        sys.exit("--at ต้องเป็น YYYY-MM-DD HH:MM")
    now = datetime.now()
    if not now + timedelta(minutes=20) <= at <= now + timedelta(days=28):
        sys.exit("ตั้งเวลาล่วงหน้าได้ 20 นาที ถึง 28 วัน")
    return at


# ---------------------------------------------------------------- YouTube
YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
             "https://www.googleapis.com/auth/youtube.readonly"]  # readonly ใช้เช็กว่าเป็นช่องไหน


def yt_service():
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError:
        sys.exit("ยังไม่ได้ติดตั้งไลบรารี Google ให้รัน: bash publish/setup.sh")

    token = SECRETS / "youtube_token.json"
    client = SECRETS / "youtube_client_secret.json"
    creds = None
    if token.exists():
        creds = Credentials.from_authorized_user_file(str(token), YT_SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:  # แอปโหมด Testing: โทเค็นหมดทุก 7 วัน ให้ล็อกอินใหม่
                print("  โทเค็น YouTube หมดอายุ เปิดเบราว์เซอร์ให้ล็อกอินใหม่…")
                creds = None
        if not creds or not creds.valid:
            if not client.exists():
                sys.exit(f"ไม่พบ {client} ดูขั้นตอนใน publish/README.md")
            if not sys.stdin.isatty():  # คิวอัตโนมัติไม่มีคนล็อกอิน ห้ามค้างรอ ไม่งั้นคิวทั้งแถวหยุด
                import subprocess
                subprocess.run(["osascript", "-e", 'display notification "สิทธิ์ YouTube หมดอายุ ต้องล็อกอินใหม่" with title "โพสต์คลิปไม่ได้"'],
                               capture_output=True)
                sys.exit("สิทธิ์ YouTube หมดอายุ ต้องล็อกอินใหม่ รัน publish.py --check ในหน้าต่าง Terminal")
            flow = InstalledAppFlow.from_client_secrets_file(str(client), YT_SCOPES)
            creds = flow.run_local_server(port=0)  # เปิดเบราว์เซอร์ให้ล็อกอินครั้งแรก
        token.write_text(creds.to_json(), encoding="utf-8")
        os.chmod(token, 0o600)
    return build("youtube", "v3", credentials=creds)


def post_youtube(ep: dict, privacy: str, at: datetime | None = None) -> dict:
    from googleapiclient.http import MediaFileUpload

    yt = yt_service()
    body = {
        "snippet": {
            "title": yt_title(ep["caption"]),
            "description": yt_description(ep["caption"]),
            "tags": hashtags(ep["caption"])[:30],
            "categoryId": "24",  # Entertainment
            "defaultLanguage": "th",
            "defaultAudioLanguage": "th",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,  # แจ้งว่าเป็นสื่อที่สร้างด้วย AI
        },
    }
    if at:  # YouTube เปิดเป็นสาธารณะเองตามเวลา ต้องอัปเป็น private
        privacy = "private"
        body["status"]["privacyStatus"] = "private"
        body["status"]["publishAt"] = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    media = MediaFileUpload(str(ep["mp4"]), mimetype="video/mp4",
                            chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"  YouTube อัปโหลด {int(status.progress() * 100)}%")
    vid = resp["id"]
    actual = resp.get("status", {}).get("privacyStatus")
    out = {"id": vid, "url": f"https://youtube.com/shorts/{vid}",
           "privacy": actual}
    if at:
        out["publish_at"] = resp.get("status", {}).get("publishAt")
        if not out["publish_at"]:
            out["note"] = "YouTube ไม่ยืนยันเวลาที่ตั้งไว้ ตรวจใน YouTube Studio"
    if actual != privacy:
        out["note"] = ("YouTube บังคับเป็น private เพราะโปรเจกต์ API ยังไม่ผ่านการตรวจ "
                       "ไปกดเปลี่ยนเป็นสาธารณะใน YouTube Studio หรือยื่นขอ audit")
    return out


# ---------------------------------------------------------------- Instagram
def http(method: str, url: str, params: dict | None = None,
         data: bytes | None = None, headers: dict | None = None) -> dict:
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        sys.exit(f"Instagram API ตอบ {e.code}: {body}")


def faststart(mp4: Path) -> Path:
    """คืนสำเนาที่ย้าย moov atom ไว้ต้นไฟล์ (ไม่เข้ารหัสใหม่ ภาพเสียงเหมือนเดิม)"""
    import shutil
    import subprocess
    import tempfile
    if not shutil.which("ffmpeg"):
        return mp4
    out = Path(tempfile.gettempdir()) / f"faststart-{mp4.name}"
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(mp4), "-c", "copy",
                        "-movflags", "+faststart", str(out)])
    return out if r.returncode == 0 else mp4


class TempHost:
    """ฝากวิดีโอชั่วคราวเป็นไฟล์แนบของ GitHub release ให้ IG ดึง แล้วลบทิ้ง
    (Meta ไม่รับการอัปไฟล์ตรงจากแอปที่ไม่ได้ใช้ Facebook Login for Business)"""

    def __init__(self, mp4: Path, extra: list | None = None):
        import subprocess
        self.sp = subprocess
        self.repo = os.environ.get("GH_TEMP_REPO", "irinxlandd/drama-poster")
        self.tag = f"tmp-{mp4.stem}-{int(time.time())}"
        self.file = mp4
        self.extra = [p for p in (extra or []) if p]
        self.urls = {}

    def __enter__(self) -> str:
        for i in range(4):   # เน็ตหลุดกลางทางทำให้ไฟล์ค้างครึ่งเดียว ล้างแล้วเริ่มใหม่ด้วยชื่อใหม่
            r = self.sp.run(["gh", "release", "create", self.tag, str(self.file), *map(str, self.extra), "--repo", self.repo,
                             "--title", "temp upload", "--notes", "ไฟล์ชั่วคราว ลบอัตโนมัติ",
                             "--prerelease"], capture_output=True, text=True)
            if r.returncode == 0:
                break
            self.sp.run(["gh", "release", "delete", self.tag, "--repo", self.repo, "--yes", "--cleanup-tag"], capture_output=True)
            if i < 3:
                time.sleep(20)
                self.tag = f"tmp-{self.file.stem}-{int(time.time())}"
        if r.returncode != 0:
            sys.exit(f"ฝากไฟล์บน GitHub ไม่สำเร็จ: {r.stderr.strip()}")
        base = f"https://github.com/{self.repo}/releases/download/{self.tag}/"
        self.urls = {p.name: base + p.name for p in self.extra}
        return base + self.file.name

    def __exit__(self, *exc) -> None:
        r = self.sp.run(["gh", "release", "delete", self.tag, "--repo", self.repo,
                         "--yes", "--cleanup-tag"], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"  ⚠️ ลบไฟล์ชั่วคราวไม่สำเร็จ ลบเองที่ github.com/{self.repo}/releases ({self.tag})")


def cover_jpg(png: Path | None) -> Path | None:
    """แปลงปก PNG เป็น JPEG (IG รับปก Reel เป็น JPEG ไม่เกิน 8 MB)"""
    if not png:
        return None
    import subprocess
    out = png.with_name("cover_ig.jpg")
    r = subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "90", str(png), "--out", str(out)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        print("  ⚠️ แปลงปกไม่สำเร็จ โพสต์โดยไม่มีปก")
        return None
    return out


def post_instagram(ep: dict, share_to_feed: bool) -> dict:
    user = os.environ.get("IG_USER_ID")
    token = os.environ.get("IG_ACCESS_TOKEN")
    if not user or not token:
        sys.exit("ยังไม่ได้ใส่ IG_USER_ID / IG_ACCESS_TOKEN ใน publish/.env ดู README")

    src = faststart(ep["mp4"])  # IG ต้องการ moov atom ไว้ต้นไฟล์
    cover = cover_jpg(ep.get("cover"))
    hosted = TempHost(src, [cover])
    with hosted as video_url:
        print("  ฝากไฟล์ชั่วคราวบน GitHub แล้ว ให้ IG ดึง…")
        # 1) สร้าง container (ถ้ามี cover/cover.png จะใช้เป็นปก Reel)
        form = {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": ig_caption(ep["caption"]),
            "share_to_feed": "true" if share_to_feed else "false",
            "access_token": token,
        }
        if cover:
            form["cover_url"] = hosted.urls[cover.name]
            print("  ใส่ปกจาก cover/cover.png")
        try:
            c = http("POST", f"{GRAPH}/{user}/media", data=urllib.parse.urlencode(form).encode())
        except SystemExit as e:
            if "cover_url" not in form:
                raise
            print(f"  ⚠️ IG ไม่รับปก ({e}) โพสต์ใหม่โดยไม่มีปก")
            form.pop("cover_url")
            c = http("POST", f"{GRAPH}/{user}/media", data=urllib.parse.urlencode(form).encode())
        cid = c["id"]
        print(f"  IG container {cid}")

        # 2) รอ IG ดึงและประมวลผล
        for _ in range(60):
            s = http("GET", f"{GRAPH}/{cid}",
                     params={"fields": "status_code,status", "access_token": token})
            code = s.get("status_code")
            if code == "FINISHED":
                break
            if code in ("ERROR", "EXPIRED"):
                sys.exit(f"IG ประมวลผลไม่ผ่าน: {s}")
            time.sleep(10)
        else:
            sys.exit("IG ประมวลผลนานเกิน 10 นาที ลองใหม่ภายหลัง")
    print("  ลบไฟล์ชั่วคราวแล้ว")

    # 3) เผยแพร่
    p = http("POST", f"{GRAPH}/{user}/media_publish", data=urllib.parse.urlencode({
        "creation_id": cid, "access_token": token}).encode())
    mid = p["id"]
    link = http("GET", f"{GRAPH}/{mid}",
                params={"fields": "permalink", "access_token": token}).get("permalink")
    return {"id": mid, "url": link}


# ---------------------------------------------------------------- Facebook Page Reels
def video_seconds(mp4: Path) -> float | None:
    import shutil
    import subprocess
    if not shutil.which("ffprobe"):
        return None
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(mp4)], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return None


def page_token(user_token: str, page_id: str) -> str:
    # ดึงโทเค็นของเพจจากโทเค็นผู้ใช้ (ถ้าโทเค็นผู้ใช้เป็นแบบ 60 วัน โทเค็นเพจจะไม่หมดอายุ)
    r = http("GET", f"{GRAPH}/me/accounts",
             params={"fields": "id,name,access_token", "limit": "100",
                     "access_token": user_token})
    for p in r.get("data", []):
        if p["id"] == page_id:
            return p["access_token"]
    names = ", ".join(f"{p['name']} ({p['id']})" for p in r.get("data", []))
    sys.exit(f"โทเค็นนี้เข้าเพจ {page_id} ไม่ได้ เพจที่เข้าได้: {names or 'ไม่มี'}")


def post_facebook(ep: dict, at: datetime | None = None) -> dict:
    page = os.environ.get("FB_PAGE_ID")
    user_token = os.environ.get("IG_ACCESS_TOKEN")
    if not page or not user_token:
        sys.exit("ยังไม่ได้ใส่ FB_PAGE_ID / IG_ACCESS_TOKEN ใน publish/.env ดู README")
    token = page_token(user_token, page)

    # 1) เริ่มอัปโหลด
    s = http("POST", f"{GRAPH}/{page}/video_reels", data=urllib.parse.urlencode({
        "upload_phase": "start", "access_token": token}).encode())
    vid = s["video_id"]
    print(f"  FB video {vid}")

    # 2) ส่งไฟล์
    size = ep["mp4"].stat().st_size
    with open(ep["mp4"], "rb") as f:
        http("POST", s.get("upload_url", f"https://rupload.facebook.com/video-upload/v21.0/{vid}"),
             data=f.read(), headers={
                 "Authorization": f"OAuth {token}",
                 "offset": "0",
                 "file_size": str(size),
                 "Content-Type": "application/octet-stream",
             })

    # 3) เผยแพร่
    form = {
        "upload_phase": "finish",
        "video_id": vid,
        "video_state": "SCHEDULED" if at else "PUBLISHED",
        "description": ep["caption"],
        "access_token": token,
    }
    if at:
        form["scheduled_publish_time"] = str(int(at.timestamp()))
    http("POST", f"{GRAPH}/{page}/video_reels", data=urllib.parse.urlencode(form).encode())
    print("  FB รอประมวลผล…")

    # 4) รอจนขึ้นเพจ
    for _ in range(60):
        st = http("GET", f"{GRAPH}/{vid}",
                  params={"fields": "status", "access_token": token}).get("status", {})
        if at and st.get("processing_phase", {}).get("status") == "complete":
            print(f"  FB ตั้งเวลาแล้ว: {st.get('publishing_phase')}")
            break
        if st.get("video_status") == "ready" and \
                st.get("publishing_phase", {}).get("status") == "complete":
            break
        if st.get("video_status") == "error":
            sys.exit(f"FB ประมวลผลไม่ผ่าน: {st}")
        time.sleep(10)
    else:
        print("  ⚠️ FB ยังประมวลผลไม่เสร็จใน 10 นาที คลิปจะขึ้นเองเมื่อเสร็จ")
    return {"id": vid, "url": f"https://www.facebook.com/reel/{vid}"}


# ---------------------------------------------------------------- check
def check_meta() -> None:
    token = os.environ.get("IG_ACCESS_TOKEN")
    if not token:
        sys.exit("ยังไม่ได้ใส่ IG_ACCESS_TOKEN ใน publish/.env")
    perms = http("GET", f"{GRAPH}/me/permissions", params={"access_token": token})
    granted = {p["permission"] for p in perms.get("data", []) if p["status"] == "granted"}
    need = {"instagram_basic", "instagram_content_publish", "pages_show_list",
            "pages_read_engagement", "pages_manage_posts"}
    for n in sorted(need):
        print(f"  {'✅' if n in granted else '❌'} {n}")
    ig = os.environ.get("IG_USER_ID")
    if ig:
        u = http("GET", f"{GRAPH}/{ig}", params={"fields": "username", "access_token": token})
        print(f"  ✅ IG: @{u.get('username')}")
    page = os.environ.get("FB_PAGE_ID")
    if page:
        pt = page_token(token, page)
        n = http("GET", f"{GRAPH}/{page}", params={"fields": "name", "access_token": pt})
        print(f"  ✅ เพจ FB: {n.get('name')}")
    missing = need - granted
    if missing:
        print(f"\n❌ ขาดสิทธิ์: {', '.join(sorted(missing))} เพิ่มใน Graph API Explorer แล้ว Generate ใหม่")
    else:
        print("\nโทเค็นพร้อมโพสต์ IG + FB")


# ---------------------------------------------------------------- status
def show_status() -> None:
    root = HERE.parent
    print(f"{'ตอน':24} YT  IG  FB")
    for d in sorted(root.iterdir()):
        if not (d / f"{d.name}.mp4").exists():
            continue
        posted = load_posted(d)
        cap = "" if (d / "caption.txt").exists() else "  (ไม่มี caption.txt)"
        marks = "  ".join((" ✅" if is_live(posted[t]) else " 🕒") if t in posted else " ·" for t in ("yt", "ig", "fb"))
        print(f"{d.name:24}{marks}{cap}")


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description="โพสต์ตอนลง YouTube Shorts + Instagram Reels + Facebook Reels")
    ap.add_argument("episode", type=Path, nargs="?", help="โฟลเดอร์ตอน เช่น npc-dejavu-ep1")
    ap.add_argument("--status", action="store_true", help="ตารางว่าตอนไหนลงที่ไหนแล้ว")
    ap.add_argument("--only", nargs="+", choices=["yt", "ig", "fb"], help="เลือกที่โพสต์ เช่น --only ig fb")
    ap.add_argument("--dry-run", action="store_true", help="แสดงสิ่งที่จะโพสต์ ไม่โพสต์จริง")
    ap.add_argument("--yes", action="store_true", help="ไม่ต้องถามยืนยัน")
    ap.add_argument("--check", action="store_true", help="เช็กโทเค็น IG/FB แบบไม่โพสต์")
    ap.add_argument("--force", action="store_true", help="โพสต์ซ้ำแม้เคยโพสต์แล้ว")
    ap.add_argument("--at", help='ตั้งเวลาล่วงหน้าบน YouTube + Facebook เช่น "2026-12-23 12:00" (เวลาไทย) ไม่ต้องเปิดเครื่องตอนลง')
    ap.add_argument("--yt-privacy", default=None, choices=["public", "private", "unlisted"])
    ap.add_argument("--no-ig-feed", action="store_true", help="ไม่แชร์ Reel ลงหน้าฟีด")
    a = ap.parse_args()

    load_env()
    if a.status:
        show_status()
        return
    if a.check:
        if os.environ.get("IG_ACCESS_TOKEN"):
            print("[Meta]")
            check_meta()
        if (SECRETS / "youtube_client_secret.json").exists():
            print("\n[YouTube]")
            ch = yt_service().channels().list(part="snippet", mine=True).execute()
            for c in ch.get("items", []):
                print(f"  ✅ ช่อง: {c['snippet']['title']} (youtube.com/channel/{c['id']})")
            if not ch.get("items"):
                print("  ❌ บัญชีนี้ไม่มีช่อง YouTube เลือกบัญชีผิดตอนล็อกอิน "
                      "ลบ publish/secrets/youtube_token.json แล้วลองใหม่")
        return
    if not a.episode:
        ap.error("ต้องระบุโฟลเดอร์ตอน")
    ep = find_episode(a.episode)
    privacy = a.yt_privacy or os.environ.get("YT_PRIVACY", "public")
    at = parse_at(a.at) if a.at else None
    targets = a.only or (["yt", "fb"] if at else ["yt", "ig", "fb"])
    if at and "ig" in targets:
        sys.exit("Instagram ตั้งเวลาล่วงหน้าผ่านระบบนี้ไม่ได้ ใช้ --only yt fb")
    posted = load_posted(ep["folder"])

    print(f"ตอน: {ep['folder'].name}" + (f"  ตั้งเวลา {at:%Y-%m-%d %H:%M}" if at else ""))
    print(f"วิดีโอ: {ep['mp4'].name} ({ep['mp4'].stat().st_size / 1e6:.1f} MB)")
    if "yt" in targets:
        print(f"\n[YouTube] สถานะ: {privacy}\n  ชื่อ: {yt_title(ep['caption'])}")
        print(f"  แท็ก: {', '.join(hashtags(ep['caption']))}")
    if "ig" in targets:
        c = ig_caption(ep["caption"])
        print(f"\n[Instagram Reels] แคปชัน {len(c)} ตัวอักษร, "
              f"{len(hashtags(c))} แฮชแท็ก, ลงฟีด: {not a.no_ig_feed}")
    if "fb" in targets:
        secs = video_seconds(ep["mp4"])
        print(f"\n[Facebook Reels] เพจ {os.environ.get('FB_PAGE_ID') or '(ยังไม่ได้ตั้ง FB_PAGE_ID)'}"
              + (f", ยาว {secs:.0f} วิ" if secs else ""))
        if secs and secs > 90:
            print("  ⚠️ Facebook Reels ผ่าน API รับไม่เกิน 90 วิ คลิปนี้อาจถูกปฏิเสธ")
    print("\n--- แคปชัน ---\n" + ep["caption"] + "\n--------------")

    todo = [t for t in targets if a.force or t not in posted]
    for t in targets:
        if t not in todo:
            print(f"ข้าม {t}: เคยโพสต์แล้ว {posted[t].get('url')} (ใช้ --force ถ้าจะโพสต์ซ้ำ)")
    if a.dry_run or not todo:
        print("\n(dry-run: ไม่ได้โพสต์)" if a.dry_run else "\nไม่มีอะไรต้องโพสต์")
        return
    if not a.yes:
        ans = input(f"\nโพสต์สาธารณะลง {' + '.join(todo)} เลยไหม? พิมพ์ yes: ").strip().lower()
        if ans != "yes":
            print("ยกเลิก")
            return

    sys.modules.setdefault("publish", sys.modules[__name__])
    import ig_cloud
    ig_cloud.claim(ep["folder"].name, todo)   # กันซ้ำกับคลิปที่สั่งจากโทรศัพท์

    failed = []
    for t in todo:
        print(f"\n== {t} ==")
        try:
            if t == "yt":
                res = post_youtube(ep, privacy, at)
            elif t == "ig":
                res = post_instagram(ep, not a.no_ig_feed)
            else:
                res = post_facebook(ep, at)
        except (SystemExit, Exception) as e:  # ที่หนึ่งพัง ยังโพสต์ที่อื่นต่อ
            msg = str(e)
            if "uploadLimitExceeded" in msg:
                msg = "YouTube จำกัดจำนวนอัปโหลดต่อวันของช่อง รอราว 24 ชม. แล้วรันใหม่"
            print(f"  ❌ {t} ไม่สำเร็จ: {msg}")
            failed.append(t)
            continue
        res["at"] = datetime.now().isoformat(timespec="seconds")
        if at:
            res["scheduled"] = at.isoformat(timespec="minutes")
        posted[t] = res
        save_posted(ep["folder"], posted)
        print(f"  ✅ {res['url']}")
        if res.get("note"):
            print(f"  ⚠️ {res['note']}")
    if failed:
        sys.exit(f"\nโพสต์ไม่สำเร็จ: {', '.join(failed)}")


if __name__ == "__main__":
    main()
