"""Post every folder in telegram-outbox/ to the UTW Daily Telegram channel.

Folder format (one folder per post):
  telegram-outbox/2026-12-21-openai-wedding/
      caption.txt          (optional, the post text)
      poll.json            (optional, sent as a poll right after the post:
                            {"question": "Cute or scary?", "options": ["Cute", "Scary"]})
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
    """Returns (chat_id, thread_id or None). Works for a channel, a group, or a topic ("room") inside a group."""
    env = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if env:
        parts = env.split(":")
        return parts[0], (parts[1] if len(parts) > 1 else None)
    if CHAT_FILE.exists() and CHAT_FILE.read_text().strip():
        lines = CHAT_FILE.read_text().split()
        return lines[0], (lines[1] if len(lines) > 1 else None)
    if DRY:
        return "@dry_run_channel", None
    updates = api("getUpdates", {"allowed_updates": json.dumps(["my_chat_member", "channel_post", "message"])})["result"]
    chats, topics = {}, {}
    for u in updates:
        for key in ("my_chat_member", "channel_post", "message"):
            if key not in u:
                continue
            m = u[key]
            chat = m["chat"]
            if chat.get("type") in ("channel", "group", "supergroup"):
                chats[chat["id"]] = (chat.get("type"), chat.get("title", ""))
            if key == "message" and m.get("message_thread_id") and m.get("is_topic_message"):
                name = ((m.get("reply_to_message") or {}).get("forum_topic_created") or {}).get("name") \
                    or (m.get("forum_topic_created") or {}).get("name") or ""
                topics[(chat["id"], m["message_thread_id"])] = name
    print("Chats the bot can see:", [(t, title) for t, title in chats.values()])
    print("Topics (rooms) the bot saw messages in:", list(topics.values()))
    print("Update types:", [k for u in updates for k in u if k != "update_id"])
    if os.environ.get("DISCOVER_ONLY") == "true":
        for cid, (t, title) in chats.items():
            info = api("getChat", {"chat_id": cid})["result"]
            print(f"CHAT {cid} type={t} title={title!r} is_forum={info.get('is_forum')}")
        die("Discover-only run, nothing posted.")
    pick = None
    for (cid, tid), name in topics.items():
        if "daily" in name.lower():
            pick = (cid, tid)
    if not pick:
        ch = [cid for cid, (t, title) in chats.items() if "daily" in title.lower()]
        if ch:
            pick = (ch[0], None)
    if not pick and len(topics) == 1:
        pick = next(iter(topics))
    if not pick and len(chats) == 1:
        pick = (next(iter(chats)), None)
    if not pick:
        die("The bot can't tell where to post yet. Make the bot an admin of the channel or group, "
            "then post any message in UTW Daily and run this again (within 24 hours).")
    cid, tid = pick
    print(f"Posting to chat {chats.get(cid, ('', ''))[1]} ({cid})" + (f", room: {topics.get(pick)} ({tid})" if tid else ""))
    CHAT_FILE.parent.mkdir(exist_ok=True)
    CHAT_FILE.write_text(f"{cid}\n{tid}\n" if tid else f"{cid}\n")
    return str(cid), (str(tid) if tid else None)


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


def mp4_size(p):
    """Read width/height from the MP4's video track header (no ffprobe needed)."""
    import struct
    data = Path(p).read_bytes()
    best = None
    i = data.find(b"tkhd")
    while i != -1:
        start = i - 4
        size = struct.unpack(">I", data[start:i])[0]
        box = data[start:start + size]
        w, h = struct.unpack(">II", box[-8:])
        w, h = w >> 16, h >> 16
        if w and h:
            best = {"width": w, "height": h}
            break
        i = data.find(b"tkhd", i + 4)
    return best


def video_size(p):
    try:
        s = mp4_size(p)
        if s:
            return s
    except Exception:
        pass
    try:
        o = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", str(p)], capture_output=True, text=True, timeout=60)
        w, h = o.stdout.strip().split(",")[:2]
        return {"width": int(w), "height": int(h)}
    except Exception:
        return {}


def post_folder(folder, chat, thread=None):
    base = {"chat_id": chat, **({"message_thread_id": thread} if thread else {})}
    cap_file = folder / "caption.txt"
    caption = cap_file.read_text(encoding="utf-8").strip() if cap_file.exists() else ""
    # Telegram members are already in the group: never ask them to "Comment WORLD"
    caption = "\n".join(l for l in caption.splitlines() if not re.search(r"comment\s+world|join our private group", l, re.I))
    caption = re.sub(r"\n{3,}", "\n\n", caption).strip()
    media = sorted([p for p in folder.iterdir() if p.suffix.lower() in IMG | VID], key=natural)
    long_caption = len(caption) > CAP_LIMIT
    cap_on_media = "" if long_caption else caption
    print(f"\nPosting {folder.name}: {len(media)} file(s), caption {len(caption)} chars")
    with tempfile.TemporaryDirectory() as tmp:
        files = [ready_image(p, tmp) if p.suffix.lower() in IMG else p for p in media]
        if not files:
            if caption:
                api("sendMessage", {**base, "text": caption[:MSG_LIMIT]})
        elif len(files) == 1:
            f = files[0]
            if f.suffix.lower() in VID:
                d = {**base, "caption": cap_on_media, "supports_streaming": "true", **video_size(f)}
                api("sendVideo", d, {"video": f})
            else:
                api("sendPhoto", {**base, "caption": cap_on_media}, {"photo": f})
        else:
            for start in range(0, len(files), 10):
                chunk = files[start:start + 10]
                items, up = [], {}
                for i, f in enumerate(chunk):
                    key = f"f{i}"
                    up[key] = f
                    item = {"type": "video" if f.suffix.lower() in VID else "photo", "media": f"attach://{key}"}
                    if item["type"] == "video":
                        item.update({"supports_streaming": True, **video_size(f)})
                    if start == 0 and i == 0 and cap_on_media:
                        item["caption"] = cap_on_media
                    items.append(item)
                api("sendMediaGroup", {**base, "media": json.dumps(items)}, up)
        if long_caption:
            api("sendMessage", {**base, "text": caption[:MSG_LIMIT]})
        poll_file = folder / "poll.json"
        if poll_file.exists():
            poll = json.loads(poll_file.read_text(encoding="utf-8"))
            opts = [str(o)[:100] for o in poll["options"]][:10]
            if len(opts) >= 2:
                api("sendPoll", {**base, "question": str(poll["question"])[:300],
                                 "options": json.dumps([{"text": o} for o in opts]),
                                 "is_anonymous": "true" if poll.get("anonymous", True) else "false",
                                 "allows_multiple_answers": "true" if poll.get("multiple", False) else "false"})
                print(f"Poll sent: {poll['question']}")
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
    chat, thread = find_chat_id()
    for folder in folders:
        post_folder(folder, chat, thread)


if __name__ == "__main__":
    main()
