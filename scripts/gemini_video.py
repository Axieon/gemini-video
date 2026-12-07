#!/usr/bin/env python3
"""Ask Gemini about video or audio: local files, files kept from an earlier call, or YouTube links.

Prints one JSON line on stdout (progress goes to stderr); exit 0 on success, 1 on failure.
Standard library only. The API key comes from the GEMINI_API_KEY environment variable, else from
the .env file in this skill's folder. The key is never printed.

Every request is logged to usage.jsonl in the skill folder; --usage summarizes it, because the
API offers no way to read the remaining free-tier quota.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://generativelanguage.googleapis.com"
SKILL_DIR = Path(__file__).resolve().parent.parent
USAGE_LOG = SKILL_DIR / "usage.jsonl"
# Tried in order: the next one is used when one is used up, overloaded, missing or silent.
MODELS = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]
# Free-tier limits as AI Studio showed them for a free-tier project (https://ai.dev/rate-limit).
# A limit Google names in a quota error overrides these.
LIMITS_AS_OF = "2026-12-07"
# A model that was overloaded (or went silent) this recently is tried last: overloaded requests
# still count against the daily free quota, and an overloaded model tends to stay overloaded.
OVERLOAD_COOLDOWN = timedelta(minutes=15)
FREE_LIMITS = {
    "gemini-3.8-flash": {"requests per minute": 5, "input tokens per minute": 250_000, "requests per day": 20},
    "gemini-3.6-flash": {"requests per minute": 5, "input tokens per minute": 250_000, "requests per day": 20},
    "gemini-3.5-flash-lite": {"requests per minute": 15, "input tokens per minute": 250_000, "requests per day": 500},
}
MIME_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mpeg": "video/mpeg", ".mpg": "video/mpg",
    ".mov": "video/mov", ".avi": "video/avi", ".flv": "video/x-flv", ".webm": "video/webm",
    ".wmv": "video/wmv", ".3gp": "video/3gpp",
    ".mp3": "audio/mp3", ".wav": "audio/wav", ".aac": "audio/aac", ".ogg": "audio/ogg",
    ".flac": "audio/flac", ".aiff": "audio/aiff", ".aif": "audio/aiff",
}
YOUTUBE = re.compile(r"^https?://(www\.|m\.)?(youtube\.com/(watch\?|shorts/|live/)|youtu\.be/)", re.I)
KEPT_FILE = re.compile(r"^files/[\w-]+$")


class Fail(Exception):
    """A failure to report as JSON, with the HTTP status (0 when there is none) and a hint.

    For quota errors, quota lists the limits Google says were hit and retry is its suggested
    wait in seconds.
    """

    def __init__(self, message, status=0, hint=None, quota=None, retry=None):
        super().__init__(message)
        self.status = status
        self.hint = hint
        self.quota = quota or []
        self.retry = retry


def log(message):
    print(message, file=sys.stderr, flush=True)


def now_utc():
    return datetime.now(timezone.utc)


def pacific_midnight(utc):
    """Start of the current day in US Pacific time, when Google resets daily quotas, in UTC.

    Python on Windows ships without time-zone data, so this applies the US daylight-saving rule
    (second Sunday of March to first Sunday of November, switching at 2:00 local) directly.
    """
    def first_sunday(month):
        day1 = datetime(utc.year, month, 1, tzinfo=timezone.utc)
        return day1 + timedelta(days=(6 - day1.weekday()) % 7)

    def offset(at):
        dst = first_sunday(3) + timedelta(days=7, hours=10) <= at < first_sunday(11) + timedelta(hours=9)
        return timedelta(hours=-7 if dst else -8)

    midnight = (utc + offset(utc)).replace(hour=0, minute=0, second=0, microsecond=0)
    # On the day the clocks change, midnight had the other offset.
    return midnight - offset(midnight - offset(utc))


def until_reset(utc=None):
    utc = utc or now_utc()
    left = pacific_midnight(utc) + timedelta(days=1) - utc
    hours, rest = divmod(int(left.total_seconds()), 3600)
    return f"{hours} h {rest // 60} min"


def describe_quota(quota_id):
    """'GenerateRequestsPerDayPerProjectPerModel-FreeTier' -> 'requests per day'."""
    q = (quota_id or "").lower()
    what = "input tokens" if "token" in q else "requests"
    period = "per day" if "perday" in q else "per minute" if "perminute" in q else ""
    return f"{what} {period}".strip()


def quota_details(error):
    """QuotaFailure violations and RetryInfo delay from a Google error body."""
    quota, retry = [], None
    for detail in error.get("details") or []:
        kind = detail.get("@type", "")
        if kind.endswith("QuotaFailure"):
            for v in detail.get("violations") or []:
                value = str(v.get("quotaValue", ""))
                quota.append({"limit": describe_quota(v.get("quotaId")),
                              "value": int(value) if value.isdigit() else value or None,
                              "model": (v.get("quotaDimensions") or {}).get("model"),
                              "id": v.get("quotaId")})
        elif kind.endswith("RetryInfo"):
            match = re.match(r"([\d.]+)s$", detail.get("retryDelay", ""))
            if match:
                retry = float(match.group(1))
    return quota, retry


def quota_hint(quota, retry):
    """Turn the quota details of a 429 into plain words."""
    if not quota:
        wait = f"Retry in {retry:.0f} s" if retry else "Waiting a minute usually clears it"
        return (f"Free-tier rate limit hit. {wait}; if it keeps failing, the daily limit is spent "
                f"(it resets at midnight Pacific, in {until_reset()}). Limits: https://ai.dev/rate-limit")
    lines = []
    for q in quota:
        name = f"{q['limit'] or 'quota'} limit" + (f" for {q['model']}" if q["model"] else "")
        size = f" ({q['value']:,})" if isinstance(q["value"], int) else ""
        if "per day" in q["limit"]:
            lines.append(f"The free {name}{size} is used up; it resets at midnight Pacific, in {until_reset()}.")
        else:
            lines.append(f"The free {name}{size} was hit; retry in {retry or 60:.0f} s.")
    return " ".join(lines)


def hint_for(status, message):
    m = message.lower()
    if "api key not valid" in m or "api_key_invalid" in m:
        return ("The key was rejected. Create a new one at https://aistudio.google.com/apikey "
                f"and put it in {SKILL_DIR / '.env'}.")
    if status == 403:
        return "The key has no access to this. Check in AI Studio that the key and its project are active."
    if status == 503:
        return "Gemini is overloaded right now. Try again in a few minutes."
    if status == 413 or "too large" in m:
        return "The file is too big (free tier: 2 GB per file). Shrink it with ffmpeg or send a shorter clip."
    return None


def load_key():
    """Return (key, where it came from), or (None, None)."""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key, "environment"
    env = SKILL_DIR / ".env"
    if env.is_file():
        # utf-8-sig: Notepad may save the file with a byte-order mark.
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip().removeprefix("export ").strip()
            name, sep, value = line.partition("=")
            if sep and name.strip() == "GEMINI_API_KEY":
                value = value.strip().strip("\"'")
                if value:
                    return value, ".env"
    return None, None


def request(method, url, key, body=None, data=None, headers=None, timeout=120):
    """Send one request to the Gemini API; returns (parsed JSON, response headers)."""
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("x-goog-api-key", key)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return (json.loads(raw) if raw else {}), resp.headers
    except urllib.error.HTTPError as e:
        try:
            error = json.loads(e.read())["error"]
            message = error["message"]
        except (ValueError, KeyError, TypeError):
            error, message = {}, str(e.reason)
        if e.code == 429:
            quota, retry = quota_details(error)
            raise Fail(message, 429, quota_hint(quota, retry), quota, retry) from None
        raise Fail(message, e.code, hint_for(e.code, message)) from None
    except OSError as e:  # URLError, timeouts, connection resets
        raise Fail(f"Network error: {getattr(e, 'reason', e)}") from None


def start_upload(path, mime, key):
    """Upload a local file with the Files API (resumable protocol, streamed from disk)."""
    size = path.stat().st_size
    log(f"uploading {path.name} ({size / 1e6:.1f} MB)...")
    _, headers = request("POST", f"{API}/upload/v1beta/files", key,
                         body={"file": {"display_name": path.name}}, headers={
                             "X-Goog-Upload-Protocol": "resumable",
                             "X-Goog-Upload-Command": "start",
                             "X-Goog-Upload-Header-Content-Length": str(size),
                             "X-Goog-Upload-Header-Content-Type": mime,
                         })
    upload_url = headers.get("X-Goog-Upload-URL")
    if not upload_url:
        raise Fail("The upload did not start: Gemini returned no upload URL.")
    with path.open("rb") as f:
        result, _ = request("POST", upload_url, key, data=f, timeout=3600, headers={
            "Content-Length": str(size),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        })
    return result["file"]


def wait_active(info, key, wait):
    """Poll an uploaded file until Gemini has processed it."""
    deadline = time.monotonic() + wait
    if info.get("state") not in ("ACTIVE", "FAILED"):
        log("waiting for Gemini to process it...")
    while info.get("state") not in ("ACTIVE", "FAILED"):
        if time.monotonic() > deadline:
            raise Fail(f"{info['name']} was still processing after {wait} s.",
                       hint="Run again with a longer --wait.")
        time.sleep(3)
        info, _ = request("GET", f"{API}/v1beta/{info['name']}", key)
    if info["state"] == "FAILED":
        raise Fail(f"Gemini could not process {info.get('displayName') or info['name']}.",
                   hint="The file may be damaged or use an odd codec: re-encode it with "
                        "ffmpeg -i in -c:v libx264 -c:a aac out.mp4")
    return info


def plan_models(models, stats, limits, now, ignore_limits=False):
    """Which models to ask, in order; returns (ready, skipped, waits).

    Models the usage log shows at their free limit are skipped (unless ignore_limits); waits
    holds (seconds, model) for those only at their per-minute limit. Models overloaded within
    OVERLOAD_COOLDOWN move to the end of ready rather than being dropped, so they are still
    tried when nothing else answers.
    """
    ready, cooling, skipped, waits, notes = [], [], [], [], []
    for model in models:
        reason, wait = (None, 0) if ignore_limits else blocked(model, stats, limits, now)
        if reason:
            skipped.append(f"{model}: {reason}")
            if wait is not None:
                waits.append((wait, model))
        elif stats.get(model, {}).get("overloaded"):
            ago = (now - stats[model]["overloaded"]).total_seconds() / 60
            cooling.append(model)
            notes.append(f"{model} ({ago:.0f} min ago)")
        else:
            ready.append(model)
    if skipped:
        log("skipping " + "; ".join(skipped) + " (by this skill's count)")
    if cooling and ready:
        log("trying last, overloaded recently: " + ", ".join(notes))
    return ready + cooling, skipped, waits


def ask(models, build, key, timeout, attempts, ignore_limits=False):
    """Ask each model in turn until one answers; returns (model, response, models skipped).

    build(model) gives (url, body). Models the usage log shows at their free limit are skipped
    without a request (unless ignore_limits); if all are only at their per-minute limit, this
    waits for the first to free up. A model that is out of quota, overloaded, missing or doesn't
    answer within the timeout (overloaded models sometimes just go silent) hands over to the
    next, with no retry: every request counts against the small free quota.
    Every request is added to attempts for the usage log.
    """
    ready, skipped, waits = plan_models(models, *tally(attempts), ignore_limits)
    if not ready:
        if not waits:
            raise Fail("Every model has used its free requests for today (by this skill's count).", 429,
                       hint=f"Daily limits reset at midnight Pacific, in {until_reset()}. --ignore-limits "
                            "tries anyway; https://ai.dev/rate-limit has Google's own numbers.")
        wait, model = min(waits)
        log(f"all models are at their per-minute limit; waiting {wait:.0f} s for {model}")
        time.sleep(max(wait, 0) + 1)
        ready = [model]

    for i, model in enumerate(ready):
        url, body = build(model)
        log(f"asking {model}...")
        entry = {"t": now_utc().isoformat(timespec="seconds"), "model": model,
                 "api": "interactions" if url.endswith("/interactions") else "generateContent"}
        attempts.append(entry)
        try:
            resp, _ = request("POST", url, key, body=body, timeout=timeout)
            entry["status"] = 200
            return model, resp, skipped
        except Fail as e:
            entry["status"] = e.status
            if e.quota:
                entry["quota"] = e.quota
            if e.status in (0, 404, 429, 500, 503) and i < len(ready) - 1:
                reason = f"HTTP {e.status}" if e.status else str(e)
                log(f"{model}: {reason}; trying {ready[i + 1]}")
                skipped.append(f"{model}: {reason}")
                continue
            raise


def read_static(resp):
    """generateContent response -> (text, unusual finish reason, tokens)."""
    candidate = (resp.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in candidate.get("content", {}).get("parts", [])
                   if not p.get("thought"))
    finish = candidate.get("finishReason")
    if not text.strip():
        reason = finish or resp.get("promptFeedback", {}).get("blockReason") or "empty response"
        raise Fail(f"Gemini returned no answer ({reason}).")
    usage = resp.get("usageMetadata", {})
    tokens = {"input": usage.get("promptTokenCount"), "output": usage.get("candidatesTokenCount"),
              "thinking": usage.get("thoughtsTokenCount")}
    for detail in usage.get("promptTokensDetails", []):
        tokens[detail.get("modality", "other").lower()] = detail.get("tokenCount")
    return text, (finish if finish != "STOP" else None), tokens


def read_interaction(resp):
    """Interactions API response -> (text, unusual status, tokens)."""
    text = "".join(c.get("text", "") for step in resp.get("steps") or []
                   if step.get("type") == "model_output" for c in step.get("content", []))
    status = resp.get("status")
    if not text.strip():
        raise Fail(f"Gemini returned no answer (status {status}).")
    usage = resp.get("usage") or {}
    tokens = {"input": usage.get("total_input_tokens"), "output": usage.get("total_output_tokens"),
              "thinking": usage.get("total_thought_tokens"), "toolUse": usage.get("total_tool_use_tokens")}
    for detail in usage.get("input_tokens_by_modality", []):
        tokens[detail.get("modality", "other").lower()] = detail.get("tokens")
    return text, (status if status not in (None, "completed") else None), tokens


def read_usage():
    """The usage log's entries, with their times parsed; unreadable lines are skipped."""
    entries = []
    lines = USAGE_LOG.read_text(encoding="utf-8").splitlines() if USAGE_LOG.is_file() else []
    for line in lines:
        try:
            entry = json.loads(line)
            entries.append((datetime.fromisoformat(entry["t"]), entry))
        except (ValueError, KeyError, TypeError):
            continue
    return entries


def write_usage(attempts, youtube):
    """Append this run's requests to the usage log; past 1 MB, keep only the last 7 days."""
    try:
        if USAGE_LOG.is_file() and USAGE_LOG.stat().st_size > 1_000_000:
            cutoff = now_utc() - timedelta(days=7)
            kept = [entry for t, entry in read_usage() if t >= cutoff]
            USAGE_LOG.write_text("".join(json.dumps(e) + "\n" for e in kept), encoding="utf-8")
        with USAGE_LOG.open("a", encoding="utf-8") as f:
            for entry in attempts:
                if youtube:
                    entry["youtube"] = youtube
                f.write(json.dumps(entry) + "\n")
    except OSError as e:
        log(f"could not write the usage log: {e}")


def counts_toward_limits(entry):
    """Answered and overloaded (5xx) requests seem to count against the quota; refused ones don't."""
    status = entry.get("status") or 0
    return status == 200 or status >= 500


def overloaded(entry):
    """Overloaded (5xx) requests, and ones that got no answer at all (status 0: timeout, network)."""
    status = entry.get("status")
    return status == 0 or (status or 0) >= 500


def tally(extra=()):
    """Per model: today's log entries (since midnight Pacific), the last minute's, and limits.

    extra adds this run's requests, which reach the log only when the run ends.
    Returns (stats, limits, now); stats[model] = {"today": [entry], "minute": [(time, entry)]},
    plus "overloaded": when its latest request within OVERLOAD_COOLDOWN was overloaded, that time.
    """
    now = now_utc()
    midnight, minute_ago = pacific_midnight(now), now - timedelta(minutes=1)
    cool_since = now - OVERLOAD_COOLDOWN
    stats, learned = {}, {}
    for t, entry in read_usage() + [(datetime.fromisoformat(e["t"]), e) for e in extra]:
        model = entry.get("model", "?")
        for q in entry.get("quota", []):
            if isinstance(q.get("value"), int) and q.get("limit"):
                learned.setdefault(q.get("model") or model, {})[q["limit"]] = q["value"]
        if t >= midnight:
            s = stats.setdefault(model, {"today": [], "minute": []})
            s["today"].append(entry)
            if t >= minute_ago:
                s["minute"].append((t, entry))
        if t >= cool_since and (overloaded(entry) or entry.get("status") == 200):
            # The latest outcome decides: an answer after an overload clears it.
            s = stats.setdefault(model, {"today": [], "minute": []})
            if t >= s.get("recent", t):
                s["recent"] = t
                if overloaded(entry):
                    s["overloaded"] = t
                else:
                    s.pop("overloaded", None)
    limits = {m: {**FREE_LIMITS.get(m, {}), **learned.get(m, {})}
              for m in set(FREE_LIMITS) | set(learned) | set(stats)}
    return stats, limits, now


def blocked(model, stats, limits, now):
    """Why the counts say model can't take a request now, and seconds until it can (None: not today)."""
    limit = limits.get(model, {})
    s = stats.get(model, {"today": [], "minute": []})
    used = sum(map(counts_toward_limits, s["today"]))
    if limit.get("requests per day") and used >= limit["requests per day"]:
        return f"daily limit used ({used}/{limit['requests per day']})", None
    recent = [t for t, entry in s["minute"] if counts_toward_limits(entry)]
    if limit.get("requests per minute") and len(recent) >= limit["requests per minute"]:
        wait = (min(recent) + timedelta(minutes=1) - now).total_seconds()
        return f"per-minute limit used ({len(recent)}/{limit['requests per minute']})", wait
    return None, 0


def usage_summary():
    """What the log says about today (since midnight Pacific) and the last minute, per model."""
    stats, limits, now = tally()
    models = {}
    for model in MODELS + sorted(set(stats) - set(MODELS)):
        s, limit = stats.get(model, {"today": [], "minute": []}), limits.get(model, {})
        today = {"requests": 0, "inputTokens": 0, "outputTokens": 0, "youtube": 0}
        errors = {}
        for entry in s["today"]:
            today["requests"] += counts_toward_limits(entry)
            if entry.get("status") == 200:
                tokens = entry.get("tokens") or {}
                today["inputTokens"] += tokens.get("input") or 0
                today["outputTokens"] += (tokens.get("output") or 0) + (tokens.get("thinking") or 0)
                today["youtube"] += entry.get("youtube", 0)
            else:
                code = str(entry.get("status") or "network")
                errors[code] = errors.get(code, 0) + 1
        if errors:
            today["errors"] = errors
        minute = {"requests": sum(counts_toward_limits(e) for _, e in s["minute"]),
                  "inputTokens": sum((e.get("tokens") or {}).get("input") or 0 for _, e in s["minute"])}
        if "requests per day" in limit:
            today["requestsLeft"] = max(0, limit["requests per day"] - today["requests"])
        if "requests per minute" in limit:
            minute["requestsLeft"] = max(0, limit["requests per minute"] - minute["requests"])
        if "input tokens per minute" in limit:
            minute["tokensLeft"] = max(0, limit["input tokens per minute"] - minute["inputTokens"])
        models[model] = {"today": today, "lastMinute": minute, "limits": limit}
        if s.get("overloaded"):
            models[model]["overloadedMinutesAgo"] = round((now - s["overloaded"]).total_seconds() / 60)

    # Pacific midnight is 07:00 or 08:00 UTC on the same date.
    midnight = pacific_midnight(now)
    return {"ok": True, "day": f"{midnight.date().isoformat()} (Pacific)",
            "resetsIn": until_reset(now), "models": models,
            "note": "Counts only requests made through this skill on this PC, while Google's limits "
                    f"are per project. Limits are AI Studio's as of {LIMITS_AS_OF} unless Google named "
                    "others in a quota error. Live numbers: https://ai.dev/rate-limit"}


def seconds(text):
    """'90', '90s', '1:30' or '1:02:03' -> seconds."""
    try:
        parts = [float(p) for p in text.strip().lower().removesuffix("s").split(":")]
    except ValueError:
        parts = []
    if not 1 <= len(parts) <= 3 or min(parts) < 0:
        raise argparse.ArgumentTypeError(f"not a time: {text!r} (use 90, 1:30 or 1:02:03)")
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


def resolve(video, key, wait, uploaded):
    """One --video argument -> (uri, mime type or None), uploading local files."""
    if YOUTUBE.match(video):
        return video, None
    if KEPT_FILE.match(video):
        info, _ = request("GET", f"{API}/v1beta/{video}", key)
        info = wait_active(info, key, wait)
        return info["uri"], info.get("mimeType")
    path = Path(video).expanduser()
    if not path.is_file():
        raise Fail(f"No such file: {video}")
    mime = MIME_TYPES.get(path.suffix.lower())
    if not mime:
        raise Fail(f"Gemini does not take {path.suffix or 'extensionless'} files.",
                   hint=f'Convert it first: ffmpeg -i "{path.name}" -c:v libx264 -c:a aac out.mp4 '
                        f'(video) or ffmpeg -i "{path.name}" out.mp3 (audio).')
    info = start_upload(path, mime, key)
    uploaded.append(info["name"])
    return wait_active(info, key, wait)["uri"], mime


def run(args, attempts):
    if args.usage:
        return usage_summary()

    key, source = load_key()
    if not key:
        raise Fail("No Gemini API key found.",
                   hint=f"Put GEMINI_API_KEY=<your key> in {SKILL_DIR / '.env'} or set the "
                        "GEMINI_API_KEY environment variable. Free keys: https://aistudio.google.com/apikey")

    if args.check:
        data, _ = request("GET", f"{API}/v1beta/models?pageSize=1000", key)
        names = {m["name"].removeprefix("models/") for m in data.get("models", [])}
        return {"ok": True, "keyFrom": source, "models": {m: m in names for m in MODELS}}

    if args.delete:
        for name in args.delete:
            if not KEPT_FILE.match(name):
                raise Fail(f"Not a kept file name: {name} (expected files/NAME)")
            request("DELETE", f"{API}/v1beta/{name}", key)
        return {"ok": True, "deleted": args.delete}

    try:
        prompt = args.prompt_file.read_text(encoding="utf-8-sig") if args.prompt_file else args.prompt
    except (OSError, UnicodeDecodeError) as e:
        raise Fail(f"Could not read the prompt file {args.prompt_file}: {e}",
                   hint="Save the prompt as a UTF-8 text file and check the path.") from None
    if not prompt or not prompt.strip():
        raise Fail("Nothing to ask: give --prompt or --prompt-file.")
    if not 1 <= len(args.video) <= 10:
        raise Fail("Give 1 to 10 --video arguments.")

    meta = {}
    if args.start is not None:
        meta["startOffset"] = f"{args.start:g}s"
    if args.end is not None:
        meta["endOffset"] = f"{args.end:g}s"
    if args.fps is not None:
        meta["fps"] = args.fps
    if args.model:
        models = [args.model] if args.no_fallback else [args.model] + [m for m in MODELS if m != args.model]
    else:
        models = MODELS

    uploaded = []
    try:
        videos = [resolve(v, key, args.wait, uploaded) for v in args.video]

        parts = []
        for uri, mime in videos:
            part = {"fileData": {"fileUri": uri}}
            if mime:
                part["fileData"]["mimeType"] = mime
            if meta and not (mime or "").startswith("audio/"):
                part["videoMetadata"] = meta
            parts.append(part)
        static_body = {"contents": [{"role": "user", "parts": parts + [{"text": prompt}]}]}
        if args.res:
            static_body["generationConfig"] = {"mediaResolution": f"MEDIA_RESOLUTION_{args.res.upper()}"}

        def static(model):
            return f"{API}/v1beta/models/{model}:generateContent", static_body

        def agentic(model):
            items = []
            for uri, mime in videos:
                audio = (mime or "").startswith("audio/")
                item = {"type": "audio" if audio else "video", "uri": uri}
                if mime:
                    item["mime_type"] = mime
                if not audio:
                    item["processing"] = "agentic"
                items.append(item)
            # store: False keeps nothing on Google's side; stored interactions hit quota errors on the free tier.
            return f"{API}/v1beta/interactions", {"model": model, "store": False,
                                                  "input": items + [{"type": "text", "text": prompt}]}

        mode, agentic_error = "static", None
        if args.agentic:
            try:
                model, resp, skipped = ask(models, agentic, key, args.timeout, attempts, args.ignore_limits)
                text, finish, tokens = read_interaction(resp)
                mode = "agentic"
            except Fail as e:
                agentic_error = (f"HTTP {e.status}: " if e.status else "") + str(e).strip().splitlines()[0][:200]
                log(f"agentic mode failed ({agentic_error}); asking again in static mode")
        if mode == "static":
            model, resp, skipped = ask(models, static, key, args.timeout, attempts, args.ignore_limits)
            text, finish, tokens = read_static(resp)
        attempts[-1]["tokens"] = {k: v for k, v in tokens.items() if v is not None}
    finally:
        if not args.keep:
            for name in uploaded:
                try:
                    request("DELETE", f"{API}/v1beta/{name}", key)
                except Fail:
                    pass  # it expires on its own after 48 h

    result = {"ok": True, "model": model, "mode": mode, "tokens": attempts[-1]["tokens"]}
    if agentic_error:
        result["agenticError"] = agentic_error
    if skipped:
        result["skipped"] = skipped
    if finish:
        result["finishReason"] = finish
    if args.keep and uploaded:
        result["kept"] = uploaded
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        result["out"] = os.path.abspath(args.out)
        result["chars"] = len(text)
    else:
        result["text"] = text
    return result


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="Ask Gemini about video or audio files and YouTube links.")
    p.add_argument("--video", action="append", default=[], metavar="FILE|URL|files/NAME",
                   help="local video or audio file, public YouTube URL, or a file kept with --keep "
                        "(repeat for up to 10)")
    p.add_argument("--prompt", help="what to ask")
    p.add_argument("--prompt-file", type=Path, help="read the prompt from a UTF-8 file")
    p.add_argument("--model", help=f"model to try first (default {MODELS[0]})")
    p.add_argument("--no-fallback", action="store_true", help="use only --model")
    p.add_argument("--res", choices=["low", "medium", "high"],
                   help="media resolution; low uses about a third of the tokens")
    p.add_argument("--fps", type=float, help="frames sampled per second (default 1)")
    p.add_argument("--start", type=seconds, help="clip start: 90, 1:30 or 1:02:03")
    p.add_argument("--end", type=seconds, help="clip end, same formats")
    p.add_argument("--agentic", action="store_true",
                   help="let Gemini navigate the video itself (long videos, targeted questions); "
                        "falls back to the normal mode if it fails")
    p.add_argument("--out", type=Path, help="write the answer to this file instead of into the JSON")
    p.add_argument("--keep", action="store_true",
                   help="keep uploads on Gemini (48 h) to ask again without re-uploading")
    p.add_argument("--delete", action="append", default=[], metavar="files/NAME",
                   help="delete files kept with --keep, then exit")
    p.add_argument("--wait", type=int, default=900, help="seconds to wait for an upload to be processed")
    p.add_argument("--timeout", type=int, default=300,
                   help="seconds to wait for each model's answer before trying the next")
    p.add_argument("--ignore-limits", action="store_true",
                   help="send even when the usage log says a model has used its free limit")
    p.add_argument("--check", action="store_true", help="check the key and models; costs nothing")
    p.add_argument("--usage", action="store_true",
                   help="summarize this skill's requests today and in the last minute; no API call")
    args = p.parse_args()
    if args.agentic and (args.start is not None or args.end is not None or args.fps is not None or args.res):
        p.error("--start, --end, --fps and --res only work without --agentic")

    attempts = []
    try:
        result = run(args, attempts)
    except Fail as e:
        result = {"ok": False, "error": str(e), "status": e.status or None, "hint": e.hint,
                  "quota": e.quota or None, "retryAfter": e.retry}
    except Exception as e:  # keep the one-JSON-line contract even for bugs
        result = {"ok": False, "error": f"Unexpected error: {type(e).__name__}: {e}",
                  "hint": "This looks like a bug in the script. Run it again; if it repeats, "
                          "report it with this error."}
    if attempts:
        write_usage(attempts, sum(1 for v in args.video if YOUTUBE.match(v)))
    print(json.dumps({k: v for k, v in result.items() if v is not None}, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
