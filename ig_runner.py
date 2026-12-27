"""โพสต์ Instagram Reels ตามเวลาบน GitHub Actions (เครื่องที่บ้านไม่ต้องเปิด)

queue/<ep>.json: {"at": epoch, "status": "queued"} ไฟล์คลิปเข้ารหัสอยู่ใน release q-<ep>
สถานะ: queued -> publishing -> posted | failed
"publishing" ถูกบันทึกก่อนกดเผยแพร่ ถ้ารอบหน้าเจอค้างอยู่ จะไม่โพสต์ซ้ำ ให้คนตรวจเอง
"""
import json, os, pathlib, subprocess, sys, tarfile, tempfile, time, urllib.error, urllib.parse, urllib.request
GRAPH = "https://graph.facebook.com/v21.0"
Q = pathlib.Path("queue")
LOOK = 3 * 3600      # หยิบคลิปที่จะถึงเวลาใน 3 ชม. แล้วรอจนตรงเวลา เผื่อ GitHub เริ่มช้า
LATE = 12 * 3600    # ช้ากว่านี้ไม่โพสต์เอง
TRIES = 3


def sh(*a, **k):
    r = subprocess.run(a, capture_output=True, text=True, **k)
    if r.returncode:
        raise RuntimeError(f"{a[0]} {a[1]}: {r.stderr.strip()[:300]}")
    return r.stdout


def http(method, url, form):
    data = urllib.parse.urlencode(form)
    req = urllib.request.Request(url + ("?" + data if method == "GET" else ""), method=method,
                                 data=None if method == "GET" else data.encode())
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"IG {e.code}: {e.read().decode(errors='replace')[:400]}")


def load(ep):
    p = Q / f"{ep}.json"
    return json.loads(p.read_text()) if p.exists() else None


def save(ep, d):
    (Q / f"{ep}.json").write_text(json.dumps(d, ensure_ascii=False, indent=1))
    sh("git", "add", "queue")
    sh("git", "-c", "user.name=github-actions[bot]", "-c",
       "user.email=41898282+github-actions[bot]@users.noreply.github.com",
       "commit", "-m", f"{ep}: {d['status']}")
    for i in range(4):
        try:
            sh("git", "pull", "--rebase"); sh("git", "push"); return
        except RuntimeError:
            if i == 3:
                raise
            time.sleep(5)


def start_tick():
    """เริ่มตัวจับเวลารายชั่วโมง ถ้ามีรออยู่แล้ว GitHub เก็บไว้แค่ตัวเดียว"""
    subprocess.run(["gh", "workflow", "run", "tick.yml"], capture_output=True)


def reachable(url):
    for i in range(12):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Range": "bytes=0-99"}), timeout=30) as r:
                if r.read(1):
                    return
        except OSError:
            pass
        time.sleep(5)
    raise RuntimeError("ลิงก์ไฟล์ชั่วคราวเปิดไม่ได้")


def prepare_retry(ep, tmp, n=4):
    """ลองซ้ำในรอบเดียวกัน ยังไม่ถึงขั้นเผยแพร่จึงไม่มีทางซ้ำ"""
    for i in range(n):
        try:
            return prepare(ep, tmp)
        except Exception as e:
            print(f"{ep}: เตรียมรอบที่ {i + 1} ไม่สำเร็จ: {e}", flush=True)
            if i == n - 1:
                raise
            time.sleep(45)


def prepare(ep, tmp):
    """ถอดรหัสคลิป ฝากให้ IG ดึง แล้วรอจน IG พร้อมเผยแพร่ คืน container id"""
    user, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    sh("gh", "release", "download", f"q-{ep}", "--pattern", "clip.enc", "--dir", tmp, "--clobber")
    sh("openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-pass", "env:CLIP_KEY",
       "-in", f"{tmp}/clip.enc", "-out", f"{tmp}/clip.tar")
    with tarfile.open(f"{tmp}/clip.tar") as t:
        t.extractall(tmp, filter="data")
    files = [f"{tmp}/video.mp4"] + ([f"{tmp}/cover.jpg"] if os.path.exists(f"{tmp}/cover.jpg") else [])
    tag = f"tmp-{ep}-{int(time.time())}"
    sh("gh", "release", "create", tag, *files, "--title", "temp upload", "--notes", "temp", "--prerelease")
    base = f"https://github.com/{os.environ['GH_REPO']}/releases/download/{tag}/"
    try:
        for f in files:   # รอจนลิงก์เปิดได้จริง ไม่งั้น IG ดึงไม่ได้ (error 2207052)
            reachable(base + os.path.basename(f))
        form = {"media_type": "REELS", "video_url": base + "video.mp4", "share_to_feed": "true",
                "caption": pathlib.Path(tmp, "caption.txt").read_text(encoding="utf-8"), "access_token": token}
        if len(files) > 1:
            form["cover_url"] = base + "cover.jpg"
        cid = http("POST", f"{GRAPH}/{user}/media", form)["id"]
        for _ in range(90):
            s = http("GET", f"{GRAPH}/{cid}", {"fields": "status_code,status", "access_token": token})
            if s.get("status_code") == "FINISHED":
                return cid
            if s.get("status_code") in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"IG ประมวลผลไม่ผ่าน: {s}")
            time.sleep(10)
        raise RuntimeError("IG ประมวลผลนานเกินไป")
    finally:
        subprocess.run(["gh", "release", "delete", tag, "--yes", "--cleanup-tag"], capture_output=True)


def one(ep):
    """คืน False ถ้าต้องมีคนมาดู"""
    sh("git", "pull", "--rebase")   # รอบก่อนอาจโพสต์ไปแล้วระหว่างรอคิว
    d = load(ep)
    if not d or d["status"] != "queued":
        print(f"{ep}: ไม่ได้รอโพสต์แล้ว ข้าม"); return True
    user, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    if time.time() > d["at"] + LATE:
        save(ep, {**d, "status": "failed", "error": "เลยเวลาเกิน 12 ชั่วโมง"}); return False
    with tempfile.TemporaryDirectory() as tmp:
        try:
            cid = prepare_retry(ep, tmp)   # เตรียมก่อนเวลา จะได้ขึ้นตรงเวลา
        except Exception as e:
            sh("git", "pull", "--rebase")
            n, d = d.get("tries", 0) + 1, load(ep) or d
            print(f"{ep}: ครั้งที่ {n} ไม่สำเร็จ: {e}")
            save(ep, {**d, "tries": n, "status": "failed" if n >= TRIES else "queued", "error": str(e)[:300]})
            return n < TRIES
    time.sleep(max(0, d["at"] - time.time()))
    sh("git", "pull", "--rebase")
    now = load(ep)
    if not now or now["status"] != "queued" or now["at"] != d["at"]:
        print(f"{ep}: ถูกย้ายหรือยกเลิก ไม่โพสต์"); return True
    save(ep, {**now, "status": "publishing"})
    try:
        mid = http("POST", f"{GRAPH}/{user}/media_publish", {"creation_id": cid, "access_token": token})["id"]
    except Exception as e:
        print(f"{ep}: เผยแพร่ไม่ชัดเจน ต้องตรวจเอง: {e}")
        save(ep, {**now, "status": "failed", "error": "ตรวจใน IG ก่อนโพสต์ซ้ำ: " + str(e)[:250]}); return False
    try:
        url = http("GET", f"{GRAPH}/{mid}", {"fields": "permalink", "access_token": token}).get("permalink", "")
    except Exception:
        url = ""
    save(ep, {**now, "status": "posted", "id": mid, "url": url, "posted": int(time.time())})
    subprocess.run(["gh", "release", "delete", f"q-{ep}", "--yes", "--cleanup-tag"], capture_output=True)
    print(f"{ep}: ✅ {url}")
    return True


def main():
    ep = os.environ.get("CHECK", "").strip()
    if ep:   # ซ้อม: ทำทุกขั้นยกเว้นกดเผยแพร่
        if not load(ep):
            sys.exit(f"ไม่มี {ep} ในคิว")
        with tempfile.TemporaryDirectory() as tmp:
            prepare_retry(ep, tmp)
        print(f"ซ้อม {ep}: ✅ IG รับคลิปแล้ว พร้อมเผยแพร่ (ไม่ได้เผยแพร่)")
        return
    ok, items = True, []
    for p in Q.glob("*.json"):
        d = json.loads(p.read_text())
        if d["status"] == "publishing":   # รอบก่อนดับกลางคัน
            save(p.stem, {**d, "status": "failed", "error": "ดับตอนกำลังเผยแพร่ ตรวจใน IG ก่อน"}); ok = False
        elif d["status"] == "queued" and d["at"] <= time.time() + LOOK:
            items.append((d["at"], p.stem))
    if items and not (os.environ.get("IG_ACCESS_TOKEN") and os.environ.get("CLIP_KEY")):
        sys.exit("ยังไม่ได้ใส่ secrets")
    for _, ep in sorted(items):
        ok = one(ep) and ok
    print(f"หยิบ {len(items)} คลิป")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
