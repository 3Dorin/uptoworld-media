"""Post every folder in telegram-outbox/ to the UTW Daily Telegram channel.

Folder format (one folder per post):
  telegram-outbox/2026-12-21-openai-wedding/
      caption.txt          (optional, the post text)
      slide1.png ...       (pictures, posted as an album in name order)
      video.mp4            (or a video)

After a folder is posted it is deleted from the outbox, so nothing is posted twice.
Needs the TELEGRAM_BOT_TOKEN secret. The channel is found automatically (or set
TELEGRAM_CHAT_ID / config/telegram_chat_id.txt).
"""
import json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTBOX = ROOT / "telegram-outbox"
CHAT_FILE = ROOT / "config" / "telegram_chat_id.txt"
DRY = os.environ.get("DRY_RUN") == "1"
_raw = os.environ.get("TELEGRAM_BOT_TOKEN", "")
_m = re.search(r"\d{6,}:[A-Za-z0-9_-]{30,}", _raw)
TOKEN = _m.group(0) if _m else _raw.strip()
IMG = {".png", ".jpg", ".jpeg", ".webp"}
VID = {".mp4", ".mov", ".m4v"}
CAP_LIMIT, MSG_LIMIT = 1024, 4096


def die(msg):
    print(f"\n*** {msg}\n")
    sys.exit(1)


def api(method, data=None, files=None):
    if DRY:
        print(f"[dry run] {method} {json.dumps({k: v for k, v in (data or {}).items() if k != 'media'})[:200]} files={list((files or {}).keys())}")
        return {"ok": True, "result": []}
    import requests
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    for attempt in range(5):
        handles = {k: (Path(p).name, open(p, "rb")) for k, p in (files or {}).items()}
        try:
            r = requests.post(url, data=data, files=handles or None, timeout=300)
        finally:
            for _, (_, fh) in handles.items():
                fh.close()
        body = r.json()
        if body.get("ok"):
            return body
        retry = (body.get("parameters") or {}).get("retry_after")
        if retry:
            print(f"Telegram asked to wait {retry}s")
            time.sleep(retry + 1)
            continue
        die(f"Telegram error on {method}: {body.get('description')}")
    die(f"Telegram kept rate-limiting {method}")


def natural(p):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def find_chat_id():
    env = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if env:
        return env
    if CHAT_FILE.exists() and CHAT_FILE.read_text().strip():
        return CHAT_FILE.read_text().strip()
    if DRY:
        return "@dry_run_channel"
    updates = api("getUpdates", {"allowed_updates": json.dumps(["my_chat_member", "channel_post", "message"])})["result"]
    chats = {}
    for u in updates:
        for key in ("my_chat_member", "channel_post"):
            if key in u:
                chat = u[key]["chat"]
                if chat.get("type") == "channel":
                    chats[chat["id"]] = chat.get("title", "")
    if not chats:
        die("The bot can't see your channel yet. Make the bot an admin of UTW Daily, "
            "then post any message in the channel and run this again (within 24 hours).")
    pick = next((cid for cid, t in chats.items() if "daily" in t.lower()), None) or next(iter(chats))
    print(f"Found channel: {chats[pick]} ({pick})")
    CHAT_FILE.parent.mkdir(exist_ok=True)
    CHAT_FILE.write_text(str(pick) + "\n")
    return str(pick)


def ready_image(p, tmp):
    """Telegram photos must be under 10 MB and under 10000 px (width + height)."""
    from PIL import Image
    with Image.open(p) as im:
        w, h = im.size
        if p.stat().st_size < 9_500_000 and w + h <= 10000:
            return p
        im = im.convert("RGB")
        if w + h > 10000:
            s = 9800 / (w + h)
            im = im.resize((int(w * s), int(h * s)), Image.LANCZOS)
        out = Path(tmp) / (p.stem + ".jpg")
        im.save(out, "JPEG", quality=95, subsampling=0)
        return out


def video_size(p):
    try:
        o = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", str(p)], capture_output=True, text=True, timeout=60)
        w, h = o.stdout.strip().split(",")[:2]
        return {"width": int(w), "height": int(h)}
    except Exception:
        return {}


def post_folder(folder, chat):
    cap_file = folder / "caption.txt"
    caption = cap_file.read_text(encoding="utf-8").strip() if cap_file.exists() else ""
    media = sorted([p for p in folder.iterdir() if p.suffix.lower() in IMG | VID], key=natural)
    long_caption = len(caption) > CAP_LIMIT
    cap_on_media = "" if long_caption else caption
    print(f"\nPosting {folder.name}: {len(media)} file(s), caption {len(caption)} chars")
    with tempfile.TemporaryDirectory() as tmp:
        files = [ready_image(p, tmp) if p.suffix.lower() in IMG else p for p in media]
        if not files:
            if caption:
                api("sendMessage", {"chat_id": chat, "text": caption[:MSG_LIMIT]})
        elif len(files) == 1:
            f = files[0]
            if f.suffix.lower() in VID:
                d = {"chat_id": chat, "caption": cap_on_media, "supports_streaming": "true", **video_size(f)}
                api("sendVideo", d, {"video": f})
            else:
                api("sendPhoto", {"chat_id": chat, "caption": cap_on_media}, {"photo": f})
        else:
            for start in range(0, len(files), 10):
                chunk = files[start:start + 10]
                items, up = [], {}
                for i, f in enumerate(chunk):
                    key = f"f{i}"
                    up[key] = f
                    item = {"type": "video" if f.suffix.lower() in VID else "photo", "media": f"attach://{key}"}
                    if start == 0 and i == 0 and cap_on_media:
                        item["caption"] = cap_on_media
                    items.append(item)
                api("sendMediaGroup", {"chat_id": chat, "media": json.dumps(items)}, up)
        if long_caption:
            api("sendMessage", {"chat_id": chat, "text": caption[:MSG_LIMIT]})
    if not DRY:
        shutil.rmtree(folder)
    print(f"Done: {folder.name}")


def main():
    if not TOKEN and not DRY:
        die("Missing the TELEGRAM_BOT_TOKEN secret. Add it in the repo's Settings > Secrets and variables > Actions.")
    if not OUTBOX.exists():
        print("No telegram-outbox folder, nothing to post.")
        return
    folders = sorted([p for p in OUTBOX.iterdir() if p.is_dir()], key=lambda p: p.name)
    if not folders:
        print("Outbox is empty, nothing to post.")
        return
    if not DRY:
        import requests
        me = requests.get(f"https://api.telegram.org/bot{TOKEN}/getMe", timeout=30).json()
        if not me.get("ok"):
            die("Telegram doesn't recognize the TELEGRAM_BOT_TOKEN secret. Copy the token again from @BotFather "
                f"(it looks like 123456789:AA...) and update the secret. (secret length {len(_raw)}, looks like a token: {bool(_m)})")
        print(f"Bot: @{me['result']['username']}")
    chat = find_chat_id()
    for folder in folders:
        post_folder(folder, chat)


if __name__ == "__main__":
    main()
