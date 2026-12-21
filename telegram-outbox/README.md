# Telegram outbox

Every folder added here is posted to the UTW Daily Telegram channel automatically, then removed.

One folder per post:

- `caption.txt`: the post text (optional)
- pictures (`.png`, `.jpg`): posted as one album, in name order (slide1, slide2, ...)
- or a video (`.mp4`)

Example: `telegram-outbox/2026-12-21-openai-wedding/`
- `poll.json` (optional): a poll sent right after the post, like `{"question": "Cute or scary?", "options": ["Cute", "Scary"]}`
