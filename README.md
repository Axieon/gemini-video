# gemini-video

A Claude Code skill that lets Claude watch video and listen to audio.

Write-up, with a test clip: [Claude can't watch video. Here's the free fix.](https://x.com/aanton_usov/status/2130041349046935913)

Claude can't see or hear video on its own. With this skill it sends the video to Google's Gemini
on a free API key, gets the answer back, and keeps working with it. Once it's installed, just ask:

- "Summarize this YouTube video with timestamps: https://www.youtube.com/watch?v=..."
- "Turn demo.mp4 into step-by-step instructions, with the commands shown on screen"
- "Transcribe this recording with speaker labels"
- "When does the error first appear in this screen recording?"

It works with local files (mp4, mov, webm, avi, mp3, wav, flac and more) and public YouTube links.

## What you need

- Claude Code
- Python 3.9 or newer. The script uses only the standard library: nothing to install.
- A free Gemini API key from [aistudio.google.com/apikey](https://aistudio.google.com/apikey). No credit card.
- Optional: ffmpeg, for converting, trimming or shrinking files.

## Install

```bash
git clone https://github.com/Axieon/gemini-video ~/.claude/skills/gemini-video
```

Copy `.env.example` to `.env` in the same folder and paste your key after `GEMINI_API_KEY=`, or
set the `GEMINI_API_KEY` environment variable instead. Then check the key (this costs nothing):

```bash
python ~/.claude/skills/gemini-video/scripts/gemini_video.py --check
```

Start a new Claude Code session and ask about a video.

## Use it without Claude

```bash
python scripts/gemini_video.py --video talk.mp4 --prompt "List the main points with MM:SS timestamps"
```

It prints one line of JSON with the answer. `--help` lists every option, and `SKILL.md` explains
them along with tips for asking good questions.

## Free-tier limits

As AI Studio showed them in December 2026:

| Model | Requests per day | Requests per minute |
|---|---|---|
| gemini-3.8-flash | 20 | 5 |
| gemini-3.6-flash | 20 | 5 |
| gemini-3.5-flash-lite | 500 | 15 |

Each model also allows 250,000 input tokens per minute. That's about 10 minutes of HD video per
request, or about 40 minutes with `--res low`. Longer videos get split into parts.

The script tries the models in that order and moves to the next when one is out of quota or
overloaded. A model that was overloaded in the last 15 minutes (and hasn't answered since) is
tried last, because overloaded requests still count against the daily limit. Every request is logged to `usage.jsonl` (time,
model, status and token counts; never prompts or file names), and the script checks that log
before sending. `--usage` shows what's left today.

Google changes models and limits. Check [ai.dev/rate-limit](https://ai.dev/rate-limit) and edit
`MODELS` and `FREE_LIMITS` at the top of `scripts/gemini_video.py` when they change.

## Privacy

On the free tier, Google may use what you send to improve its products, and human reviewers may
see it. The skill tells Claude to ask before sending anything that looks private. Uploads are
deleted from Gemini as soon as the answer arrives. If you turn on billing for the key's project,
Google stops using your data.

## License

MIT. See [LICENSE](LICENSE).
