# -*- coding: utf-8 -*-
import os
import re
import sys
import json
import time
import glob
import shutil
import hashlib
import tempfile
import subprocess
from datetime import datetime, timedelta, timezone

import requests

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
TARGET_CHANNEL = os.environ.get("TARGET_CHANNEL", "").strip()
SIGNATURE = os.environ.get("SIGNATURE", "📣 عضویت در کانال ما").strip()
MANUAL_URL = os.environ.get("MANUAL_URL", "").strip()
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "5"))
MAX_PER_PAGE = 1  # حداکثر ریلز جدید از هر پیج در هر نوبت

QUIET_START = 0
QUIET_END = 0
STRIP_MENTIONS = True
STRIP_HASHTAGS = True

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PAGES_FILE = os.path.join(BASE_DIR, "pages.txt")
SENT_FILE = os.path.join(BASE_DIR, "sent.json")
COOKIES_FILE = os.path.join(BASE_DIR, "cookies.txt")

# User-Agent موبایل هم‌خوان با کوکی‌های گرفته‌شده از گوشی
UA = (
    "Mozilla/5.0 (Linux; Android 13; SM-S908B) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Mobile Safari/537.36"
)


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


def load_cookies_dict(path):
    cookies = {}
    if not os.path.exists(path):
        return cookies
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith("#HttpOnly_"):
                line = line[len("#HttpOnly_"):]
            elif line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                cookies[parts[5]] = parts[6]
    return cookies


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
    data["shortcodes"] = data["shortcodes"][-2000:]
    data["hashes"] = data["hashes"][-2000:]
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
            raw_user = parts[0].strip()
            m = re.search(r"instagram\.com/([A-Za-z0-9._]+)", raw_user, re.I)
            user = m.group(1) if m else raw_user.lstrip("@").strip("/")
            tags = parts[1].strip() if len(parts) > 1 else ""
            if user and user.lower() not in ("p", "reel", "reels", "tv", "stories"):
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
        body = cleaned[:880].rsplit(" ", 1)[0] + "..." if len(cleaned) > 880 else cleaned
        parts.append(esc(body))
    if fixed_tags:
        parts.append(esc(fixed_tags))
    if SIGNATURE:
        parts.append(SIGNATURE)
    return "\n\n".join(parts)[:1020]


def extract_shortcode(url):
    m = re.search(r"instagram\.com/(?:[^/]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)", url, re.I)
    return m.group(1) if m else ""


def make_ig_session(cookies, username):
    sess = requests.Session()
    for k, v in cookies.items():
        sess.cookies.set(k, v, domain=".instagram.com")
    sess.headers.update({
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9,fa;q=0.8",
        "X-IG-App-ID": "936619743392459",
        "X-ASBD-ID": "129477",
        "X-CSRFToken": cookies.get("csrftoken", ""),
        "X-Requested-With": "XMLHttpRequest",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
        "Referer": f"https://www.instagram.com/{username}/reels/",
    })
    return sess


# ==================== استخراج جدیدترین ریلزها با ۳ روش پشتیبان ====================

def fetch_reels_method_feed(sess, username, limit=8):
    """روش ۱: اندپوینت مستقیم فید کاربر (بدون نیاز به user_id)."""
    found = []
    try:
        r = sess.get(
            f"https://www.instagram.com/api/v1/feed/user/{username}/username/?count=12",
            timeout=20,
        )
        print(f"  [روش ۱ - feed] HTTP {r.status_code}")
        if r.status_code != 200:
            print(f"    ↳ پاسخ: {r.text[:140].replace(chr(10), ' ')}")
            return []
        data = r.json()
        for item in data.get("items") or []:
            if item.get("media_type") != 2:
                continue
            code = item.get("code")
            if not code:
                continue
            ts = int(item.get("taken_at") or 0)
            cap = (item.get("caption") or {}).get("text") or ""
            v_versions = item.get("video_versions") or []
            v_url = v_versions[0].get("url", "") if v_versions else ""
            found.append({
                "code": code,
                "url": f"https://www.instagram.com/reel/{code}/",
                "ts": ts,
                "caption": cap,
                "video_url": v_url,
            })
    except Exception as e:
        print(f"  [روش ۱ - feed] خطا: {e}")
    return found[:limit]


def fetch_reels_method_clips(sess, username, limit=8):
    """روش ۲: دریافت شناسه پیج از web_profile_info و سپس خواندن تب clips."""
    found = []
    user_id = None
    try:
        r = sess.get(
            f"https://www.instagram.com/api/v1/users/web_profile_info/?username={username}",
            timeout=20,
        )
        print(f"  [روش ۲ - profile] HTTP {r.status_code}")
        if r.status_code != 200:
            print(f"    ↳ پاسخ: {r.text[:140].replace(chr(10), ' ')}")
            return []
        user_obj = (r.json().get("data") or {}).get("user") or {}
        user_id = user_obj.get("id")
        edges = (user_obj.get("edge_owner_to_timeline_media") or {}).get("edges") or []
        for edge in edges:
            node = edge.get("node") or {}
            if node.get("is_video") and node.get("shortcode"):
                cap_edges = (node.get("edge_media_to_caption") or {}).get("edges") or []
                cap = cap_edges[0]["node"]["text"] if cap_edges else ""
                found.append({
                    "code": node["shortcode"],
                    "url": f"https://www.instagram.com/reel/{node['shortcode']}/",
                    "ts": int(node.get("taken_at_timestamp") or 0),
                    "caption": cap,
                    "video_url": node.get("video_url") or "",
                })
    except Exception as e:
        print(f"  [روش ۲ - profile] خطا: {e}")

    if user_id:
        try:
            r2 = sess.post(
                "https://www.instagram.com/api/v1/clips/user/",
                data={
                    "target_user_id": str(user_id),
                    "page_size": str(max(limit, 8)),
                    "include_feed_video": "true",
                },
                timeout=20,
            )
            print(f"  [روش ۲ - clips] HTTP {r2.status_code}")
            if r2.status_code == 200:
                for item in r2.json().get("items") or []:
                    media = item.get("media") or {}
                    code = media.get("code")
                    if not code:
                        continue
                    v_versions = media.get("video_versions") or []
                    found.append({
                        "code": code,
                        "url": f"https://www.instagram.com/reel/{code}/",
                        "ts": int(media.get("taken_at") or 0),
                        "caption": (media.get("caption") or {}).get("text") or "",
                        "video_url": v_versions[0].get("url", "") if v_versions else "",
                    })
        except Exception as e:
            print(f"  [روش ۲ - clips] خطا: {e}")
    return found


def fetch_reels_method_instaloader(cookies, username, limit=8):
    """روش ۳: استفاده از instaloader با تزریق کوکی‌ها."""
    found = []
    try:
        import instaloader

        L = instaloader.Instaloader(quiet=True, user_agent=UA)
        for k, v in cookies.items():
            L.context._session.cookies.set(k, v, domain=".instagram.com")
        if cookies.get("csrftoken"):
            L.context._session.headers.update({"X-CSRFToken": cookies["csrftoken"]})

        profile = instaloader.Profile.from_username(L.context, username)
        checked = 0
        for post in profile.get_posts():
            checked += 1
            if post.is_video:
                found.append({
                    "code": post.shortcode,
                    "url": f"https://www.instagram.com/reel/{post.shortcode}/",
                    "ts": int(post.date_utc.timestamp()),
                    "caption": post.caption or "",
                    "video_url": post.video_url or "",
                })
            if len(found) >= limit or checked >= 14:
                break
        print(f"  [روش ۳ - instaloader] ویدیو پیداشده: {len(found)}")
    except Exception as e:
        print(f"  [روش ۳ - instaloader] خطا: {e}")
    return found


def fetch_newest_reels(username, limit=8):
    cookies = load_cookies_dict(COOKIES_FILE)
    if not cookies.get("sessionid"):
        print("  ⚠️ کوکی sessionid در IG_COOKIES پیدا نشد!")
        return []

    sess = make_ig_session(cookies, username)
    all_items = fetch_reels_method_feed(sess, username, limit=limit)
    if not all_items:
        all_items = fetch_reels_method_clips(sess, username, limit=limit)
    if not all_items:
        all_items = fetch_reels_method_instaloader(cookies, username, limit=limit)

    # حذف تکراری‌ها و مرتب‌سازی از جدیدترین به قدیمی‌ترین (عبور از پین‌شده‌ها)
    by_code = {}
    for item in all_items:
        code = item["code"]
        if code not in by_code or item["ts"] > by_code[code]["ts"]:
            by_code[code] = item

    ordered = sorted(by_code.values(), key=lambda x: x["ts"], reverse=True)
    return ordered[:limit]


# ==================== دانلود ویدیو ریلز و ارسال به تلگرام ====================

def download_direct_video(video_url, workdir, shortcode):
    if not video_url:
        return None
    out_path = os.path.join(workdir, f"{shortcode}.mp4")
    try:
        with requests.get(video_url, headers={"User-Agent": UA}, stream=True, timeout=60) as r:
            if r.status_code != 200:
                return None
            total = 0
            with open(out_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > 49.5 * 1024 * 1024:
                        return None
                    f.write(chunk)
        if os.path.exists(out_path) and os.path.getsize(out_path) > 30_000:
            return out_path
    except Exception as e:
        print(f"  ⚠️ خطای دانلود مستقیم ویدیو: {e}")
    return None


def download_reel(url, direct_video_url="", preset_caption=""):
    shortcode = extract_shortcode(url)
    workdir = tempfile.mkdtemp(prefix="reel_")
    caption = preset_caption or ""

    # ۱. دانلود سریع مستقیم از لینک ویدیوی API (اگر موجود باشد)
    if direct_video_url:
        direct_path = download_direct_video(direct_video_url, workdir, shortcode or "reel")
        if direct_path:
            return {
                "shortcode": shortcode or hashlib.md5(url.encode()).hexdigest()[:11],
                "caption": caption,
                "video_path": direct_path,
                "workdir": workdir,
            }

    # ۲. دانلود با yt-dlp (روش مطمئن و اصلی برای لینک دستی یا پشتیبان)
    has_ffmpeg = shutil.which("ffmpeg") is not None
    fmt = "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b" if has_ffmpeg else "b[ext=mp4]/b"

    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-warnings",
        "--write-info-json",
        "--max-filesize", "49M",
        "-f", fmt,
        "-o", os.path.join(workdir, "%(id)s.%(ext)s"),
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

    videos = []
    for ext in ("*.mp4", "*.mov", "*.mkv"):
        videos.extend(glob.glob(os.path.join(workdir, ext)))
    videos = [v for v in sorted(set(videos)) if os.path.getsize(v) <= 49.5 * 1024 * 1024]

    if not videos:
        shutil.rmtree(workdir, ignore_errors=True)
        return None

    return {
        "shortcode": shortcode or hashlib.md5(url.encode()).hexdigest()[:11],
        "caption": caption,
        "video_path": videos[0],
        "workdir": workdir,
    }


def send_reel_to_channel(video_path, caption):
    payload = {
        "chat_id": TARGET_CHANNEL,
        "caption": caption,
        "parse_mode": "HTML",
        "supports_streaming": "true",
    }
    with open(video_path, "rb") as f:
        return tg_call("sendVideo", payload, {"video": f})


def main():
    if not BOT_TOKEN or not TARGET_CHANNEL:
        print("❌ متغیرهای BOT_TOKEN یا TARGET_CHANNEL تنظیم نشده‌اند.")
        sys.exit(1)

    sent = load_sent()

    # حالت ۱: ارسال دستی یک لینک از Run workflow
    if MANUAL_URL:
        print(f"🔗 دانلود دستی لینک: {MANUAL_URL}")
        dl = download_reel(MANUAL_URL)
        if not dl:
            print("❌ دانلود ریلز ناموفق بود.")
            sys.exit(1)
        cleaned = clean_caption(dl["caption"])
        res = send_reel_to_channel(dl["video_path"], build_final_caption(cleaned, ""))
        shutil.rmtree(dl["workdir"], ignore_errors=True)
        print("نتیجه تلگرام:", res.get("ok"), res.get("description", ""))
        if res.get("ok") and dl["shortcode"] not in sent["shortcodes"]:
            sent["shortcodes"].append(dl["shortcode"])
            save_sent(sent)
        return

    # حالت ۲: بررسی خودکار لیست پیج‌ها و دانلود جدیدترین ریلزها
    if is_quiet_hour():
        print("🌙 در ساعات سکوت شبانه هستیم.")
        return

    pages = load_pages()
    if not pages:
        print("⚠️ هیچ پیجی در فایل pages.txt ثبت نشده است.")
        return

    published_total = 0
    for username, tags in pages:
        if published_total >= MAX_PER_RUN:
            break

        print(f"🎬 بررسی جدیدترین ریلزهای @{username}...")
        reels = fetch_newest_reels(username, limit=8)
        print(f"  ↳ تعداد ریلزهای پیداشده: {len(reels)}")

        sent_from_page = 0
        for item in reels:
            if published_total >= MAX_PER_RUN or sent_from_page >= MAX_PER_PAGE:
                break

            code = item["code"]
            if code in sent["shortcodes"]:
                continue

            print(f"  ⬇️ دانلود ریلز: {item['url']}")
            dl = download_reel(item["url"], item.get("video_url", ""), item.get("caption", ""))
            if not dl:
                print(f"  ⚠️ دانلود ناموفق (یا حجم بالای 50MB): {item['url']}")
                continue

            sc = dl["shortcode"]
            cleaned = clean_caption(dl["caption"])
            c_hash = caption_hash(cleaned)

            if sc in sent["shortcodes"] or (c_hash and c_hash in sent["hashes"]):
                shutil.rmtree(dl["workdir"], ignore_errors=True)
                continue

            res = send_reel_to_channel(dl["video_path"], build_final_caption(cleaned, tags))
            shutil.rmtree(dl["workdir"], ignore_errors=True)

            if res.get("ok"):
                print(f"  ✅ منتشر شد: {sc}")
                sent["shortcodes"].append(sc)
                if c_hash:
                    sent["hashes"].append(c_hash)
                published_total += 1
                sent_from_page += 1
                time.sleep(2)
            else:
                print(f"  ❌ خطای تلگرام برای {sc}: {res.get('description')}")

        time.sleep(3)

    save_sent(sent)
    print(f"🏁 پایان اجرا | کل ریلزهای جدید منتشرشده: {published_total}")


if __name__ == "__main__":
    main()
