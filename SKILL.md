---
name: gemini-video
description: Watch and listen to video or audio by sending it to Google's Gemini API (free-tier key) through a bundled script, for local files (mp4, mov, webm, avi, mp3, wav and more) or public YouTube links. Use it whenever the user wants a video or recording summarized, transcribed, turned into notes, chapters or steps, searched for a moment or timestamp, compared with another, or checked for what is shown or said, including "what happens in this clip" or a pasted YouTube URL. Claude cannot see or hear video itself, so use this instead of guessing from a file name or a few extracted frames. Not for making or editing video.
---

# Video and audio understanding through Gemini

Claude can't watch video or hear audio. Gemini can: it looks at a video one frame per second
together with its soundtrack, and answers questions about it, with timestamps. The script
`scripts/gemini_video.py` in this skill's folder (the base directory above) uploads the video,
asks the question, prints the answer and deletes the upload. It needs only Python 3.9+.

## Run it

```bash
python "<skill dir>/scripts/gemini_video.py" --video "<file, YouTube URL or files/NAME>" --prompt "<question>"
```

Use a tool timeout of 600000 ms. For uploads over about 500 MB, run it in the background.
Progress lines go to stderr; the result is one JSON line on stdout: exit 0 answered, 1 failed.

| Option | Use |
|---|---|
| `--video X` | Local file, public YouTube URL, or `files/NAME` kept by `--keep`. Repeat for up to 10. |
| `--prompt "…"` / `--prompt-file F` | The question. Use a UTF-8 file for long prompts or ones with quotes. |
| `--start 1:30` `--end 2:45` | Only look at that part (also `90` or `1:02:03`). Applies to every video in the call. |
| `--fps 5` | Sample more frames per second for fast action (default 1). Pair with a short clip. |
| `--res low` | Fewer tokens per frame (about a third on HD video). Use for videos over ~10 min (see "Limits"). |
| `--agentic` | Gemini navigates the video itself, loading only the parts it needs. Experimental and so far unreliable on the free tier: read "Agentic mode" below before using it. |
| `--out answer.md` | Write the answer to a file instead of into the JSON (long transcripts). |
| `--keep` | Keep the upload on Gemini for 48 h; the JSON's `kept` lists `files/NAME` to reuse. |
| `--delete files/NAME` | Delete a kept upload now instead of waiting 48 h. |
| `--model M` / `--no-fallback` | Pick the model (see "Which model"). By default it tries `gemini-3.8-flash`, then `gemini-3.6-flash`, then `gemini-3.5-flash-lite`. |
| `--timeout S` | Seconds to wait for each model (default 300) before moving to the next. |
| `--wait S` | Seconds to wait for Gemini to process an upload (default 900). Raise it for very large files. |
| `--ignore-limits` | Send even when the usage log says a model has used its free limit. |
| `--check` | Checks the key and models. Costs nothing. |
| `--usage` | Summarizes this skill's requests today and in the last minute (see below). No API call. |

The answer: `{"ok": true, "model": "…", "mode": "static", "text": "…", "tokens": {"input": …, "video": …, "output": …}}`

- `skipped` lists models it moved past: used up by the log's count, overloaded (HTTP 503; it
  doesn't retry the same model, since each request spends the small quota), or refused. An answer
  from a later model is normal; mention it only if quality matters.
- A model that was overloaded or silent in the last 15 minutes, and hasn't answered since, is
  tried last instead of first (stderr says "trying last, overloaded recently"). It is still tried
  if the others fail.
- `finishReason: "MAX_TOKENS"` means the answer was cut off: split the video with `--start`/`--end`.
- On failure: `{"ok": false, "error": "…", "status": 429, "hint": "…"}`. Tell the user the error
  and the hint. Don't retry key or permission errors.
- A 429 (quota) may carry `quota` (which limit: requests or input tokens, per minute or per day,
  its size and model) and `retryAfter` in seconds; the hint already says it in words. A
  per-minute limit: wait `retryAfter` (or a minute) and retry once. A per-day limit: stop and
  tell the user when it resets.

### Which model, and the free limits

Free-tier limits per model, as AI Studio showed them for a free-tier project in December 2026:

| Model | Requests per minute | Input tokens per minute | Requests per day |
|---|---|---|---|
| `gemini-3.8-flash` (best) | 5 | 250,000 | **20** |
| `gemini-3.6-flash` | 5 | 250,000 | **20** |
| `gemini-3.5-flash-lite` | 15 | 250,000 | **500** |

The two Flash models allow only 20 requests a day each, so keep them for questions where detail
matters (dense tutorials, subtle visual questions, careful transcripts). For batches, simple
questions (what happens, how long, what color, when does X happen) and anything you'll ask
several times, use `--model gemini-3.5-flash-lite`: in testing it was as accurate on those.

3.8 Flash is often overloaded on the free tier: from October to December 2026 it answered about
a third of requests, and the rest returned HTTP 503. Overloaded requests still count against the
20 a day (AI Studio's count matched the log's answered plus overloaded requests), which is why a
recently overloaded model goes to the back of the line.

### Free-tier usage

Google offers no way to read the remaining free quota through the API, so the script logs every
request (time, model, status, token counts; never prompts or file names) to `usage.jsonl` in the
skill folder. Before each request it checks that log against the limits above: a model that has
used its daily requests is skipped without sending anything, one at its per-minute limit is
skipped too, and if every model is only at its per-minute limit it waits (up to a minute) for
the first to free up. If every model is used up for the day it fails at once with when they
reset. Answered and overloaded requests count; refused (429) ones don't. A limit Google names in
a quota error replaces the built-in one.

`--usage` summarizes the log per model, with no API call:

- `today`: requests, `requestsLeft`, tokens, YouTube requests and errors since midnight Pacific
  time, when Google resets daily limits; `resetsIn` says how long until then.
- `lastMinute`: requests and input tokens, with `requestsLeft` and `tokensLeft`.

Run it when the user asks how much free usage is left, before a batch of several videos, or
after a quota error. The log only sees this skill's requests from this PC while Google counts
per project, so the real numbers can be lower: say so, and point to https://ai.dev/rate-limit.

### Agentic mode

`--agentic` uses Gemini's newer Interactions API: the model reads the transcript first, then pulls
in only the frames it needs. Google says it uses up to 88% fewer tokens on long videos, but it is
slower and wasteful on clips under ~5 minutes or for broad summaries, so use the normal mode for
those. It can't be combined with `--start`, `--end`, `--fps` or `--res`.

If agentic mode fails, the script asks again in the normal mode by itself; the JSON then has
`"mode": "static"` and `agenticError`. When last tested (October 2026) it failed on the free tier
every time (Google-side errors on 3.5 Flash-Lite, quota errors on 3.6 Flash, 3.8 Flash
overloaded), so for now it mostly costs extra time. Prefer `--res low` plus `--start`/`--end`
for long videos.

## Before sending anything: privacy

On the free tier Google may use what is sent to improve its products, and human reviewers may
see it. Public YouTube videos and ordinary footage the user asked about are fine. If a file looks
private (family or personal recordings, meetings, client work, screen recordings that could show
passwords or other people's data), ask the user once before sending it.

## Asking well

- Ask for `MM:SS` timestamps. They are usually right to the second, but can be off by 1 s.
- With `--start`/`--end`, some models count from the clip's start rather than the video's. Ask for
  "timestamps from the start of the full video", or add the clip start yourself, and say which.
- Be specific: instead of "summarize", ask "list each step the presenter does, with its MM:SS and
  the exact command shown on screen".
- Transcripts: ask for verbatim text with speaker labels and timestamps, and use `--out`.
- Speech and on-screen content are reliable; descriptions of other sounds (pitch, music, noises)
  can be wrong in the details. In testing, a constant tone was described as rising in pitch.
- Several questions about one video: put them all in one prompt. Each call re-reads the whole
  video and spends tokens again. For follow-ups later, use `--keep` on the first call, reuse
  `--video files/NAME`, and `--delete` it when done.
- To see an exact moment yourself, pull that frame out and Read the image:
  `ffmpeg -ss 01:15 -i in.mp4 -frames:v 1 frame.png`.

## Limits (free tier)

- **Length**: the real cap is 250,000 input tokens per minute, not the 1M context: one request
  can't be bigger, and big requests within the same minute add up. Video costs about 300 tokens
  per second of HD video at default resolution and about 100 with `--res low` (90 measured), so:

  | Video length | What to do |
  |---|---|
  | up to ~10 min | default |
  | ~10 to 40 min | `--res low` |
  | over ~40 min | split into parts of up to 30 min with `--res low --start … --end …`, one call per part, on `--model gemini-3.5-flash-lite` (each part is a request) |

  For a local file, check its length first (prints seconds):
  `ffprobe -v error -show_entries format=duration -of csv=p=0 "in.mp4"`. A YouTube video's
  length isn't known up front: use `--res low` for lectures, streams and anything the user calls
  long. A 429 naming input tokens per minute means the request was too big: split it. The script
  waits out per-minute request limits, but not token limits, so space big parts a minute apart.
- **Files**: 2 GB each. Uploads are deleted after the answer; kept ones expire after 48 h.
- **YouTube**: public videos only (not private or unlisted), up to 8 hours of YouTube video a day.
- **Requests**: see "Which model, and the free limits" above; `--usage` tracks them.
- **Formats**: video mp4, mov, webm, avi, mpeg, mpg, flv, wmv, 3gp; audio mp3, wav, aac, ogg, flac,
  aiff. Convert others first: `ffmpeg -i in.mkv -c:v libx264 -c:a aac out.mp4` or
  `ffmpeg -i in.m4a out.mp3`.
- **Too big**: shrink it. Gemini sees at most 258 tokens a frame, so resolution barely matters:
  `ffmpeg -i in.mp4 -vf scale=-2:480 -c:v libx264 -crf 28 -c:a aac -b:a 64k small.mp4`.

## Setup problems

These need the user; tell them what to do rather than working around it.

- **No key**: the user puts `GEMINI_API_KEY=<key>` in `<skill dir>/.env` (`.env.example` is the
  template). Free keys come from https://aistudio.google.com/apikey. Never ask for the key in chat,
  and never open or print `.env`; the script reads it.
- **Key rejected or HTTP 403**: create a new key in AI Studio and update `.env`.
- **`python` not found**: install Python 3.9 or newer.

Free-tier use costs nothing. If the user turns on billing for the key's project, Google stops
using the data, and 3.8 Flash costs $0.75 per million input tokens through 2026 ($1.50 from
2027): a 10-minute HD video at default resolution is about 180k tokens, roughly $0.14.
