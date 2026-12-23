# -*- coding: utf-8 -*-
import os
import re
import sys
import json
import glob
import shutil
import hashlib
import tempfile
import importlib.util
import subprocess
from datetime import datetime, timedelta, timezone

import requests

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
TARGET_CHANNEL = os.environ.get("TARGET_CHANNEL", "").strip()
SIGNATURE = os.environ.get("SIGNATURE", "📣 عضویت در کانال ما").strip()
MANUAL_URL = os.environ.get("MANUAL_URL", "").strip()
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "2"))

# ساعات سکوت شبانه به وقت ایران (برای خاموش کردن هر دو را 0 بگذار)
QUIET_START = 23
QUIET_END = 7
STRIP_MENTIONS = True
STRIP_HASHTAGS = True

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PAGES_FILE = os.path.join(BASE_DIR, "pages.txt")
SENT_FILE = os.path.join(BASE_DIR, "sent.json")
COOKIES_FILE = os.path.join(BASE_DIR, "cookies.txt")


def tg_call(method, payload=None, files=None, timeout=180):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    if files:
        r = requests.post(url, data=payload or {}, files=files, timeout=timeout)
    else:
        r = requests.post(url, json=payload or {}, timeout=timeout)
    return r.json()


def esc(text):
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_en_digits(s):
    return str(s or "").translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def is_quiet_hour():
    if QUIET_START == QUIET_END:
        return False
    h = datetime.now(timezone(timedelta(hours=3, minutes=30))).hour
    return (QUIET_START <= h < QUIET_END) if QUIET_START < QUIET_END else (h >= QUIET_START or h < QUIET_END)


def load_sent():
    if os.path.exists(SENT_FILE):
        try:
            with open(SENT_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return {
                "shortcodes": list(data.get("shortcodes", [])),
                "hashes": list(data.get("hashes", [])),
            }
        except Exception:
            pass
    return {"shortcodes": [], "hashes": []}


def save_sent(data):
    data["shortcodes"] = data["shortcodes"][-1500:]
    data["hashes"] = data["hashes"][-1500:]
    with open(SENT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_pages():
    pages = []
    if not os.path.exists(PAGES_FILE):
        return pages
    with open(PAGES_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("|", 1)
            user = parts[0].strip().lstrip("@")
            tags = parts[1].strip() if len(parts) > 1 else ""
            if user:
                pages.append((user, tags))
    return pages


def caption_hash(text):
    t = to_en_digits(text).replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    t = re.sub(r"https?://\S+|@\S+|#\S+", " ", t)
    t = re.sub(r"[^\u0600-\u06FFa-zA-Z0-9\s]", " ", t).lower()
    t = re.sub(r"\s+", " ", t).strip()
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:24] if len(t) >= 15 else ""


def clean_caption(raw_text):
    text = (raw_text or "").strip()
    if STRIP_MENTIONS:
        text = re.sub(r"@[a-zA-Z0-9._]{2,}", "", text)
        text = re.sub(r"https?://\S+", "", text)
    if STRIP_HASHTAGS:
        text = re.sub(r"#[\u0600-\u06FFa-zA-Z0-9_]+", "", text)
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not re.fullmatch(r"[\s•|.\-ـ—–:：👇👉👈🆔📢📣🔗]+", ln)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def build_final_caption(cleaned, fixed_tags):
    parts = []
    if cleaned:
        body = cleaned[:900].rsplit(" ", 1)[0] + "..." if len(cleaned) > 900 else cleaned
        parts.append(esc(body))
    if fixed_tags:
        parts.append(esc(fixed_tags))
    if SIGNATURE:
        parts.append(SIGNATURE)
    return "\n\n".join(parts)[:1020]


def extract_shortcode(url):
    m = re.search(r"instagram\.com/(?:[^/]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", url, re.I)
    return m.group(1) if m else ""


def collect_media_files(folder):
    files = []
    for ext in ("*.mp4", "*.mov", "*.mkv", "*.jpg", "*.jpeg", "*.png", "*.webp"):
        files.extend(glob.glob(os.path.join(folder, ext)))
    files = sorted(set(files))
    v_stems = {os.path.splitext(f)[0] for f in files if f.lower().endswith((".mp4", ".mov", ".mkv"))}
    out = []
    for f in files:
        stem, ext = os.path.splitext(f)
        if ext.lower() in (".jpg", ".jpeg", ".png", ".webp") and stem in v_stems:
            continue
        if os.path.getsize(f) <= 49.5 * 1024 * 1024:
            out.append(f)
    return out[:10]


def download_post(url):
    shortcode = extract_shortcode(url)
    workdir = tempfile.mkdtemp(prefix="ig_")
    caption = ""
    has_ffmpeg = shutil.which("ffmpeg") is not None
    fmt = "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b" if has_ffmpeg else "b[ext=mp4]/b"

    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-warnings",
        "--write-info-json",
        "--max-filesize", "49M",
        "-f", fmt,
        "-o", os.path.join(workdir, "%(id)s_%(autonumber)s.%(ext)s"),
    ]
    if has_ffmpeg:
        cmd += ["--merge-output-format", "mp4"]
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 20:
        cmd += ["--cookies", COOKIES_FILE]
    cmd.append(url)

    subprocess.run(cmd, capture_output=True, text=True, timeout=120)

    for jf in sorted(glob.glob(os.path.join(workdir, "*.info.json"))):
        try:
            with open(jf, "r", encoding="utf-8") as f:
                info = json.load(f)
            caption = caption or info.get("description") or info.get("title") or ""
            shortcode = shortcode or info.get("id") or ""
        except Exception:
            pass

    media = collect_media_files(workdir)

    if not media and shortcode and importlib.util.find_spec("instaloader"):
        il_dir = os.path.join(workdir, "il")
        os.makedirs(il_dir, exist_ok=True)
        subprocess.run([
            sys.executable, "-m", "instaloader",
            "--no-video-thumbnails",
            "--no-compress-json",
            "--dirname-pattern", il_dir,
            "--filename-pattern", "{shortcode}_{date_utc}",
            "--", f"-{shortcode}",
        ], capture_output=True, text=True, timeout=90)
        media = collect_media_files(il_dir)
        if not caption:
            for tf in glob.glob(os.path.join(il_dir, "*.txt")):
                with open(tf, "r", encoding="utf-8") as f:
                    caption = f.read().strip()
                break

    if not media:
        shutil.rmtree(workdir, ignore_errors=True)
        return None

    return {
        "shortcode": shortcode or hashlib.md5(url.encode()).hexdigest()[:11],
        "caption": caption,
        "media": media,
        "workdir": workdir,
    }


def fetch_page_urls(username, limit=5):
    urls = []
    for target in (f"https://www.instagram.com/{username}/reels/", f"https://www.instagram.com/{username}/"):
        cmd = [
            sys.executable, "-m", "yt_dlp",
            "--flat-playlist",
            "--playlist-end", str(limit),
            "--dump-single-json",
            "--no-warnings",
        ]
        if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 20:
            cmd += ["--cookies", COOKIES_FILE]
        cmd.append(target)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=75)
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                data = json.loads(proc.stdout)
                for e in data.get("entries") or []:
                    u = e.get("webpage_url") or e.get("url")
                    if not u and e.get("id"):
                        u = f"https://www.instagram.com/p/{e['id']}/"
                    if u and u not in urls:
                        urls.append(u)
            except Exception:
                pass
        if urls:
            break
    return urls[:limit]


def publish_media(media_files, caption):
    if len(media_files) == 1:
        path = media_files[0]
        is_vid = path.lower().endswith((".mp4", ".mov", ".mkv"))
        payload = {"chat_id": TARGET_CHANNEL, "caption": caption, "parse_mode": "HTML"}
        if is_vid:
            payload["supports_streaming"] = "true"
        with open(path, "rb") as f:
            return tg_call("sendVideo" if is_vid else "sendPhoto", payload, {"video" if is_vid else "photo": f})

    media_list = []
    handles = {}
    try:
        for i, path in enumerate(media_files[:10]):
            key = f"file{i}"
            is_vid = path.lower().endswith((".mp4", ".mov", ".mkv"))
            item = {"type": "video" if is_vid else "photo", "media": f"attach://{key}"}
            if i == 0 and caption:
                item["caption"] = caption
                item["parse_mode"] = "HTML"
            media_list.append(item)
            handles[key] = open(path, "rb")
        return tg_call(
            "sendMediaGroup",
            {"chat_id": TARGET_CHANNEL, "media": json.dumps(media_list, ensure_ascii=False)},
            handles,
            timeout=240,
        )
    finally:
        for fh in handles.values():
            fh.close()


def main():
    if not BOT_TOKEN or not TARGET_CHANNEL:
        print("❌ متغیرهای BOT_TOKEN یا TARGET_CHANNEL در GitHub Secrets تنظیم نشده‌اند.")
        sys.exit(1)

    sent = load_sent()

    # حالت ۱: ارسال لینک تکی به صورت دستی از دکمه Run workflow
    if MANUAL_URL:
        print(f"🔗 دانلود دستی لینک: {MANUAL_URL}")
        dl = download_post(MANUAL_URL)
        if not dl:
            print("❌ دانلود ناموفق بود (کوکی را چک کنید).")
            sys.exit(1)
        cleaned = clean_caption(dl["caption"])
        res = publish_media(dl["media"], build_final_caption(cleaned, ""))
        shutil.rmtree(dl["workdir"], ignore_errors=True)
        print("نتیجه تلگرام:", res.get("ok"), res.get("description", ""))
        if res.get("ok"):
            if dl["shortcode"] not in sent["shortcodes"]:
                sent["shortcodes"].append(dl["shortcode"])
            save_sent(sent)
        return

    # حالت ۲: بررسی خودکار پیج‌های داخل pages.txt
    if is_quiet_hour():
        print("🌙 در ساعات سکوت شبانه هستیم؛ ارسالی انجام نشد.")
        return

    pages = load_pages()
    if not pages:
        print("⚠️ فایلی به نام pages.txt پیدا نشد یا پیجی در آن ثبت نشده.")
        return

    published = 0
    for username, tags in pages:
        if published >= MAX_PER_RUN:
            break
        print(f"📸 بررسی پیج @{username}...")
        urls = fetch_page_urls(username, limit=5)
        for u in urls:
            if published >= MAX_PER_RUN:
                break
            sc_pre = extract_shortcode(u)
            if sc_pre and sc_pre in sent["shortcodes"]:
                continue

            dl = download_post(u)
            if not dl:
                continue

            sc = dl["shortcode"]
            cleaned = clean_caption(dl["caption"])
            c_hash = caption_hash(cleaned)

            if sc in sent["shortcodes"] or (c_hash and c_hash in sent["hashes"]):
                shutil.rmtree(dl["workdir"], ignore_errors=True)
                continue

            res = publish_media(dl["media"], build_final_caption(cleaned, tags))
            shutil.rmtree(dl["workdir"], ignore_errors=True)

            if res.get("ok"):
                print(f"✅ ارسال شد: {sc}")
                sent["shortcodes"].append(sc)
                if c_hash:
                    sent["hashes"].append(c_hash)
                published += 1
            else:
                print(f"❌ خطا در ارسال {sc}: {res.get('description')}")

    save_sent(sent)
    print(f"🏁 پایان اجرا | تعداد پست‌های منتشرشده: {published}")


if __name__ == "__main__":
    main()
