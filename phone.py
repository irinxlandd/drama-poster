"""รับคำสั่งโพสต์จากโทรศัพท์ผ่าน GitHub issue (เครื่องที่บ้านไม่ต้องเปิด)

หัวข้อ issue:  post <ep> now | post <ep> 2026-12-30 14:00 | test <ep> now
รับเฉพาะ issue ที่เจ้าของ repo เปิด (เช็กใน phone.yml) และคลิปที่ฝากไว้ด้วย ig_cloud.py stage (status ready)
ก่อนส่งแต่ละที่จะบันทึก "publishing" ไว้ก่อน ถ้าดับกลางทางจะไม่ส่งซ้ำเอง
"""
import json, os, pathlib, re, subprocess, sys, tarfile, tempfile, time
from datetime import datetime
import ig_runner as R
import publish as P

NAME = {"fb": "Facebook", "yt": "YouTube", "ig": "Instagram"}


def parse(title):
    m = re.fullmatch(r"\s*(post|test)\s+([a-z0-9][a-z0-9-]{1,60})\s+(now|\d{4}-\d\d-\d\d \d\d:\d\d)\s*", title or "")
    if not m:
        raise ValueError("อ่านคำสั่งไม่ออก กดปุ่มจากห้องพรูฟใหม่อีกครั้ง")
    return m[1], m[2], None if m[3] == "now" else P.parse_at(m[3])


def why(e):
    m = str(e)
    if "uploadLimitExceeded" in m:
        return "YouTube จำกัดจำนวนอัปต่อวัน ลองใหม่หลัง 07:00"
    for k in ("IG_ACCESS_TOKEN", "CLIP_KEY", "YT_TOKEN"):   # กันรหัสหลุดในคอมเมนต์สาธารณะ
        v = os.environ.get(k)
        if v:
            m = m.replace(v, "***")
    return re.sub(r"(access_token|refresh_token|client_secret)[\"'=:\s]+[^\s\"'&,}]+", r"\1 ***", m)[:200]


def unpack(ep, tmp):
    R.sh("gh", "release", "download", f"q-{ep}", "--pattern", "clip.enc", "--dir", tmp, "--clobber")
    R.sh("openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-pass", "env:CLIP_KEY",
         "-in", f"{tmp}/clip.enc", "-out", f"{tmp}/clip.tar")
    with tarfile.open(f"{tmp}/clip.tar") as t:
        t.extractall(tmp, filter="data")
    os.remove(f"{tmp}/clip.tar")
    full = pathlib.Path(tmp, "caption_full.txt")
    return {"mp4": pathlib.Path(tmp, "video.mp4"),
            "caption": (full if full.exists() else pathlib.Path(tmp, "caption.txt")).read_text(encoding="utf-8").strip()}


def yt_ready():
    t = os.environ.get("YT_TOKEN", "").strip()
    if not t:
        raise RuntimeError("ยังไม่ได้ใส่รหัส YouTube บน GitHub")
    P.SECRETS.mkdir(exist_ok=True)
    f = P.SECRETS / "youtube_token.json"
    f.write_text(t); os.chmod(f, 0o600)


def test(ep, out):
    with tempfile.TemporaryDirectory() as tmp:
        c = unpack(ep, tmp)
        out.append(f"✅ เปิดคลิปได้ {c['mp4'].stat().st_size / 1e6:.0f} MB")
        def fb(): P.page_token(os.environ["IG_ACCESS_TOKEN"], os.environ["FB_PAGE_ID"])
        def yt():
            yt_ready()
            if not P.yt_service().channels().list(part="id", mine=True).execute().get("items"):
                raise RuntimeError("บัญชีนี้ไม่มีช่อง")
        def ig():
            with tempfile.TemporaryDirectory() as t2:
                R.prepare_retry(ep, t2, 2)
        for k, f in (("fb", fb), ("yt", yt), ("ig", ig)):
            try:
                f(); out.append(f"✅ {NAME[k]} พร้อม")
            except (SystemExit, Exception) as e:
                out.append(f"❌ {NAME[k]}: {why(e)}")
    out.append("นี่คือการซ้อม ไม่ได้โพสต์อะไร")
    return not any(x.startswith("❌") for x in out)


def post(ep, at, out):
    d = R.load(ep)
    if not d or d["status"] != "ready":
        raise ValueError("คลิปนี้ไม่ได้รอโพสต์อยู่ อาจสั่งไปแล้วหรือยังไม่ได้ฝากไว้ เช็กในห้องพรูฟก่อน")
    yt_ready()   # ยังไม่มีรหัส YouTube ให้หยุดก่อนโพสต์ทุกที่
    d = {**d, "status": "working", "order": int(time.time()), "at": int(at.timestamp() if at else time.time())}
    R.save(ep, d)   # จองคลิปก่อน คำสั่งซ้ำจะไม่ผ่านด่านบน
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        c = unpack(ep, tmp)
        for k in ("fb", "yt"):
            try:
                if k == "yt":
                    yt_ready()
                    P.yt_service()   # สิทธิ์ต้องใช้ได้ก่อนบันทึกว่ากำลังส่ง
                d = {**d, k: {"status": "publishing"}}; R.save(ep, d)
                r = P.post_facebook(c, at) if k == "fb" else P.post_youtube(c, "public", at)
                r["at"] = datetime.now().isoformat(timespec="seconds")
                if at:
                    r["scheduled"] = at.isoformat(timespec="minutes")
                d = {**d, k: r}
                out.append(f"✅ {NAME[k]} {'ตั้งเวลาแล้ว' if at else 'ขึ้นแล้ว'} {r['url']}" + (f" ({r['note']})" if r.get("note") else ""))
            except (SystemExit, Exception) as e:
                ok = False
                d = {**d, k: {"status": "failed", "error": why(e)}}
                out.append(f"❌ {NAME[k]}: {why(e)}")
            R.save(ep, d)
    d = {**d, "status": "queued"}; R.save(ep, d)
    if at:
        out.append(f"✅ Instagram เข้าคิว {at:%d/%m %H:%M} น.")
        R.start_tick()
    else:
        done = R.one(ep); n = R.load(ep) or {}
        if n.get("url"):
            out.append(f"✅ Instagram ขึ้นแล้ว {n['url']}")
        elif done:   # เตรียมไม่ผ่านแต่ยังลองใหม่ได้ ตัวจับเวลาจะหยิบต่อ
            out.append("🕒 Instagram ยังไม่ขึ้น จะลองใหม่เองภายใน 1 ชั่วโมง"); R.start_tick()
        else:
            ok = False; out.append("❌ Instagram: " + why(n.get("error", "ไม่ทราบสาเหตุ")))
    return ok


def main():
    num, out, ok = os.environ["ISSUE"], [], False
    try:
        kind, ep, at = parse(os.environ.get("TITLE", ""))
        ok = test(ep, out) if kind == "test" else post(ep, at, out)
    except (SystemExit, Exception) as e:
        out.append("❌ " + why(e))
    text = "\n\n".join(out)
    print(text)
    subprocess.run(["gh", "issue", "comment", num, "--body", text])
    subprocess.run(["gh", "issue", "close", num, "--reason", "completed" if ok else "not planned"])
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
