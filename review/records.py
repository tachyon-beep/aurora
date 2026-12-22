"""Read agent records and artifacts through scoped evidence mounts or a frozen snapshot."""

import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote, urlencode

from aurora_history import views
from aurora_history.indexer import Indexer
from aurora_history.records import arg_summary
from aurora_history.server import VIEWS, HostRuntime, host_status
from aurora_history.sources import DirectorySource
from aurora_history.store import Store
from aurora_history.views_common import (
    Snapshot,
    clip,
    int_param,
    key_param,
    limit_param,
    raw_line,
    shown_kind,
)
from review.reading import reading_view
from stage import blog, browse, data, diag, sensecam

FILE_ROUTES = {"roots", "browse", "file", "download", "media", "diff", "blog", "sense"}
MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}
HISTORY_ROUTES = {path.removeprefix("/api/") for path in VIEWS} | {
    "activity",
    "reading",
    "recent",
    "raw",
    "field-download",
}


@dataclass
class RecordResponse:
    status: int
    mime: str
    body: bytes | BinaryIO
    length: int
    headers: dict = field(default_factory=dict)

    @classmethod
    def json(cls, body, status=200):
        encoded = json.dumps(body, ensure_ascii=True).encode("ascii")
        return cls(status, "application/json", encoded, len(encoded))

    @classmethod
    def attachment(cls, body, name, *, size=None):
        # Only generated field names or a URL-encoded filesystem name enter headers.
        disp = "attachment; filename*=UTF-8''" + quote(name, safe="", errors="replace")
        length = len(body) if size is None else size
        return cls(200, "application/octet-stream", body, length, {"Content-Disposition": disp})


ACTION_CHARS = 140
MATCH_CHARS = 110


def _one_line(value):
    return clip(" ".join(value.split()), ACTION_CHARS)


def _actions(conn, seq):
    """What an entry did: each tool it called, with the argument that says most about the call."""
    rows = conn.execute(
        """SELECT substr(name,1,80) AS name, arguments, result_state, self_edit
           FROM calls WHERE seq=? ORDER BY pos LIMIT 6""",
        (seq,),
    )
    return [
        {
            "name": row["name"],
            "arg": arg_summary(row["name"], row["arguments"], _one_line),
            "result_state": row["result_state"],
            "self_edit": row["self_edit"],
        }
        for row in rows
    ]


def _named(snap, entry):
    """The life and turn an entry belongs to, which is how every page names it."""
    place = snap.place(entry["seq"])
    if place is None or place["life_ix"] is None:
        return {"kind": entry["kind"], "turn": None, "life": None}
    life = snap.lives[place["life_ix"]]["ordinal"]
    return {"kind": shown_kind(place), "turn": place["turn"], "life": life}


def _around(text, term):
    """The text on both sides of the first place a term occurs, as (before, match, after)."""
    at = text.lower().find(term.lower())
    if at < 0:
        return None
    end = at + len(term)
    before = ("…" if at > MATCH_CHARS else "") + text[max(0, at - MATCH_CHARS) : at]
    after = text[end : end + MATCH_CHARS] + ("…" if len(text) > end + MATCH_CHARS else "")
    return [before, text[at:end], after]


def _matches(conn, seqs, phrase, term):
    """Where a search found each listed entry: the field, and the text around the match.

    The index matches words and ignores accents and punctuation, so the term itself can be
    missing from a text it found. Such an entry is listed without an excerpt.
    """
    listed = f"seq IN ({','.join('?' * len(seqs))})"
    found = {}
    # An entry's own reply is indexed last and says most, so it is looked at first.
    for query, args in (
        (
            f"SELECT seq,field,text FROM fts WHERE fts MATCH ? AND {listed} ORDER BY rowid DESC",
            (phrase, *seqs),
        ),
        (f"SELECT seq,'call',arguments FROM calls WHERE {listed} ORDER BY seq,pos", seqs),
        (f"SELECT seq,'summary',summary FROM review_summaries WHERE {listed}", seqs),
    ):
        for seq, name, text in conn.execute(query, args):
            if seq not in found and text and (parts := _around(text, term)):
                found[seq] = {"field": name, "text": parts}
    return found


class ReviewIndexer(Indexer):
    """Capture each provider summary during ingestion, from the bytes already in memory."""

    def _ingest(self, conn, raw, segment, line, offset):
        super()._ingest(conn, raw, segment, line, offset)
        # Most entries omit this field. Avoid a second decode for those rows.
        if b'"reasoning_summary"' not in raw:
            return
        try:
            entry = json.loads(raw)
            choices = (entry.get("response") or {}).get("choices") or []
            value = choices[0]["message"].get("reasoning_summary") if choices else None
        except (ValueError, TypeError, AttributeError, IndexError, KeyError, RecursionError):
            return
        if isinstance(value, str) and value:
            conn.execute(
                """INSERT INTO review_summaries(seq,summary)
                   SELECT max(seq), ? FROM entries""",
                (value,),
            )


class Records:
    def __init__(self, snapshot_dir, state_dir, agent_count, source_factory=None):
        self.snapshot = Path(snapshot_dir).resolve() if snapshot_dir is not None else None
        self.live = source_factory is not None
        self.captured_at = None
        self.blog_enabled = {}
        if self.snapshot is not None and source_factory is None:
            manifest = data.open_contained(self.snapshot, self.snapshot / "fleet.json")
            if manifest is not None:
                with manifest:
                    fleet = json.load(manifest)
                self.captured_at = fleet.get("captured_at")
                self.blog_enabled = {
                    row["agent"]: row.get("blog_enabled", True) for row in fleet.get("agents", [])
                }
        self.prepare_lock = threading.Lock()
        self.runtimes = {}
        for n in range(1, agent_count + 1):
            state = Path(state_dir) / f"agent-{n}"
            source = (
                source_factory(n)
                if source_factory
                else DirectorySource(
                    self.snapshot / f"agent-{n}/transcripts", self.snapshot / f"agent-{n}/telemetry"
                )
            )
            store = Store(state / "index.sqlite")
            indexer = ReviewIndexer(store, source, state / "segments")
            self.runtimes[n] = HostRuntime(n, store, indexer, None, {"status": "indexing"})

    def prepare(self):
        """Update each history index off the request path. Safe to repeat after a capture."""
        with self.prepare_lock, ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self._index, self.runtimes.values()))

    @staticmethod
    def _index(runtime):
        with closing(runtime.store.connect()) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS review_summaries
                            (seq INTEGER PRIMARY KEY, summary TEXT)""")
        while True:
            result = runtime.indexer.cycle()
            if result["live_complete"] or result["error"] or not result["new_entries"]:
                break
        with closing(runtime.store.connect()) as conn:
            previous = runtime.status.get("cache_cursor", 0)
            cursor, totals = Records._usage(conn, previous, runtime.status.get("cache"))
        runtime.status = host_status(result) | {
            "cache_cursor": cursor,
            "cache": totals,
            "live_complete": result["live_complete"],
            "observed_at": time.time(),
        }

    @staticmethod
    def _usage(conn, cursor=0, previous=None):
        """Read new core usage once per index cycle. Rotations preserve sequence numbers."""
        totals = (
            dict(previous) if previous else {"prompt": 0, "cached": 0, "measured": 0, "missing": 0}
        )
        for seq, stream, raw in conn.execute(
            "SELECT seq,stream,usage FROM entries WHERE seq>? ORDER BY seq", (cursor,)
        ):
            cursor = seq
            if stream != "core":
                continue
            try:
                usage = json.loads(raw)
                prompt = usage["prompt_tokens"]
                cached = usage["prompt_tokens_details"]["cached_tokens"]
                if type(prompt) is not int or type(cached) is not int or not 0 <= cached <= prompt:
                    raise ValueError
            except (ValueError, KeyError, TypeError, RecursionError):
                totals["missing"] += 1
                continue
            totals["prompt"] += prompt
            totals["cached"] += cached
            totals["measured"] += 1
        return cursor, totals

    def roots(self, n):
        if self.snapshot is None:
            return {}
        base = self.snapshot / f"agent-{n}"
        shared = self.snapshot / "shared"
        roots = {name: base / name for name in ("telemetry", "transcripts", "stage_state")}
        roots.update({name: shared / name for name in ("diode", "press", "sense", "video")})
        if not roots["press"].exists():
            # Before 2026-12-22 the press was a folder of the diode volume.
            roots["press"] = shared / "diode/press"
        if self.live:
            del roots["stage_state"], roots["video"]
        roots["work"] = base / "telemetry/work"
        return {
            name: path
            for name, path in roots.items()
            if not any(
                parent.is_symlink()
                for parent in [path, *path.parents]
                if parent.is_relative_to(self.snapshot)
            )
            and path.is_dir()
        }

    def get(self, agent, route, params):
        runtime = self.runtimes.get(agent) if type(agent) is int else None
        if runtime is None:
            return RecordResponse.json({"error": "agent_not_found"}, 404)
        try:
            if route in FILE_ROUTES or route.startswith("diag/"):
                return self._file_view(agent, route, params)
            if route not in HISTORY_ROUTES:
                raise views.NotFound("route_not_found")
            if runtime.status["status"] == "indexing":
                return RecordResponse.json({"error": "indexing"}, 503)
            with closing(runtime.store.connect()) as conn:
                conn.execute("PRAGMA query_only=ON")
                conn.execute("BEGIN")
                if route == "recent":
                    return RecordResponse.json(
                        self._recent(runtime, conn) | {"cache": runtime.status.get("cache")}
                    )
                if route == "activity":
                    return RecordResponse.json(self._activity(runtime, conn, params))
                if route == "reading":
                    return RecordResponse.json(reading_view(runtime, conn, params))
                if route == "raw":
                    key = key_param(params)
                    row = conn.execute("SELECT seq FROM entries WHERE key=?", (key,)).fetchone()
                    if row is None:
                        raise views.NotFound("entry_not_found")
                    return RecordResponse.attachment(
                        raw_line(runtime, conn, row["seq"]), key + ".json"
                    )
                if route == "field-download":
                    body = views.download_field(
                        runtime, conn, params.get("key"), params.get("field")
                    )
                    return RecordResponse.attachment(
                        body, f"{params['key'][:16]}-{params['field']}.txt"
                    )
                out = VIEWS["/api/" + route](runtime, conn, params)
                if route == "entry":
                    row = conn.execute(
                        "SELECT summary FROM review_summaries WHERE seq=?", (out["seq"],)
                    ).fetchone()
                    out["reasoning_summary"] = row["summary"] if row else None
                    for key, delta in (("earlier", -1), ("later", 1)):
                        neighbor = conn.execute(
                            """SELECT key FROM entries WHERE seq=? AND seq<=
                            (SELECT max_seq FROM revisions WHERE id=?)""",
                            (out["seq"] + delta, out["revision"]),
                        ).fetchone()
                        out[key] = neighbor["key"] if neighbor else None
                return RecordResponse.json({"host": agent} | out)
        except views.NotFound as exc:
            return RecordResponse.json({"error": exc.error}, 404)
        except views.BadRequest as exc:
            return RecordResponse.json({"error": "bad_request", "detail": str(exc)}, 400)
        except views.RevisionUnavailable as exc:
            return RecordResponse.json(
                {"error": "revision_unavailable", "revision": exc.newest}, 409
            )
        except (views.SourceFailed, data.DirectoryLimitError, OSError):
            return RecordResponse.json({"error": "source_unavailable"}, 503)

    @staticmethod
    def _recent(runtime, conn):
        """Compact, core-only rows for fleet highlights, including stable keys."""
        snap = Snapshot.load(runtime, conn, {})
        rows = conn.execute(
            """SELECT seq, key, kind, timestamp, epoch, substr(output,1,200) AS output,
                      error IS NOT NULL AS error
               FROM entries WHERE stream='core' ORDER BY seq DESC LIMIT 40"""
        )
        entries = []
        for row in rows:
            entries.append(dict(row) | _named(snap, row) | {"actions": _actions(conn, row["seq"])})
        return {"entries": entries}

    @staticmethod
    def _activity(runtime, conn, params):
        snap = Snapshot.load(runtime, conn, {})
        where = ["e.seq < ?"]
        args = [int_param(params, "before", default=2**63 - 1)]
        if at := params.get("at"):
            if len(at) > 80 or data.parse_epoch(at) is None:
                raise views.BadRequest("invalid timestamp")
            where.append("e.timestamp=?")
            args.append(at)
        if since := params.get("since"):
            try:
                start = float(since)
            except ValueError:
                raise views.BadRequest("invalid start time") from None
            if not math.isfinite(start) or start < 0:
                raise views.BadRequest("invalid start time")
            where.append("e.epoch>?")
            args.append(start)
        if params.get("infrastructure") == "1":
            roots = ("/diode", "/press", "/sense", "/video", "/pump", "/state", "/build")
            where.append(
                "EXISTS (SELECT 1 FROM calls c WHERE c.seq=e.seq AND ("
                + " OR ".join("instr(c.arguments, ?) > 0" for _ in roots)
                + " OR c.name GLOB 'diode_*' OR c.name GLOB 'video_*'))"
            )
            args.extend(roots)
        if stream := params.get("stream"):
            where.append("e.stream=?")
            args.append(stream)
        if term := params.get("q", "").strip():
            if len(term) > 200 or "\0" in term:
                raise views.BadRequest("query must be at most 200 characters")
            # Quote a literal phrase before handing it to the FTS5 grammar.
            phrase = '"' + term.replace('"', '""') + '"'
            where.append("""(e.seq IN (SELECT seq FROM fts WHERE fts MATCH ?)
                         OR e.seq IN (SELECT seq FROM calls WHERE instr(lower(name),lower(?))>0
                         OR instr(lower(arguments),lower(?))>0)
                         OR instr(lower(s.summary),lower(?))>0)""")
            args.extend([phrase, term, term, term])
        limit = limit_param(params, 50)
        rows = conn.execute(
            """SELECT e.seq,e.key,e.stream,e.kind,e.model,e.epoch,substr(e.output,1,1200) AS output,
               CASE WHEN s.summary IS NULL THEN substr(e.reasoning,1,400) END AS reasoning,
               substr(e.error,1,400) AS error,substr(s.summary,1,1200) AS reasoning_summary
               FROM entries e LEFT JOIN review_summaries s ON e.seq=s.seq WHERE """
            + " AND ".join(where)
            + " ORDER BY e.seq DESC LIMIT ?",
            (*args, limit + 1),
        ).fetchall()
        entries = [dict(row) for row in rows[:limit]]
        found = _matches(conn, [e["seq"] for e in entries], phrase, term) if term else {}
        for entry in entries:
            entry |= _named(snap, entry)
            entry["actions"] = _actions(conn, entry["seq"])
            entry["match"] = found.get(entry["seq"])
        return {
            "entries": entries,
            "streams": [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT stream FROM entries WHERE stream != '' ORDER BY stream"
                )
            ],
            "has_earlier": len(rows) > limit,
        }

    def _file_view(self, n, route, params):
        roots = self.roots(n)
        if route == "roots":
            return RecordResponse.json({"roots": sorted(roots)})
        if route == "blog":
            if not self.blog_enabled.get(n, True):
                raise views.NotFound("publication_disabled")
            if "diode" not in roots:
                raise views.NotFound("diode_unavailable")
            return RecordResponse.json(self._blog(roots["diode"], params))
        if route == "sense":
            if "sense" not in roots:
                raise views.NotFound("sense_unavailable")
            return RecordResponse.json(self._sense(roots["sense"], n))
        if route == "diff":
            root = roots.get("work")
            if root is None:
                raise views.NotFound("work_unavailable")
            with ExitStack() as stack:
                files = []
                for name in ("agent_stock.py", "agent.py"):
                    handle = data.open_contained(root, root / name)
                    if handle is None:
                        raise views.NotFound("mirror_unavailable")
                    files.append(stack.enter_context(handle))
                return RecordResponse.json(
                    {"diff": browse.unified_diff_text(*files, "agent_stock.py", "agent.py")}
                )
        if route.startswith("diag/"):
            return RecordResponse.json(self._diag(roots, route, params))
        root = roots.get(params.get("root"))
        path = params.get("path", "")
        if root is None or "\0" in path or ".." in Path(path).parts or Path(path).is_absolute():
            raise views.NotFound("path_not_found")
        target = browse.resolve_within(root, path)
        if target is None:
            raise views.NotFound("path_not_found")
        if route == "browse":
            try:
                entries = browse.list_directory(target, root=root)
            except FileNotFoundError:
                # The diode creates these output folders when it first writes to them.
                if (
                    params["root"] == "diode"
                    and path in {"published", "spoken", "blog"}
                    and root.is_dir()
                    and not (root / path).is_symlink()
                ):
                    entries = []
                else:
                    raise views.NotFound("directory_not_found") from None
            except NotADirectoryError:
                raise views.NotFound("directory_not_found") from None
            return RecordResponse.json({"entries": entries})
        mime = MEDIA_TYPES.get(Path(target).suffix.lower())
        if route == "media" and not mime:
            raise views.NotFound("unsupported_media")
        handle = data.open_contained(root, target)
        if handle is None:
            raise views.NotFound("file_not_found")
        if route == "file":
            return RecordResponse.json(
                browse.read_text_preview(handle, tail=params.get("tail") == "1")
            )
        size = os.fstat(handle.fileno()).st_size
        limit = 512 * 2**20
        if route == "media":
            limit = 32 * 2**20
            if params["root"] == "sense":
                limit = sensecam.FRAME_MAX_BYTES
            elif params["root"] == "diode" and path.startswith("spoken/"):
                limit = 4_000_000
        if size > limit:
            handle.close()
            return RecordResponse.json({"error": "file_too_large"}, 413)
        if route == "download":
            return RecordResponse.attachment(handle, os.path.basename(target), size=size)
        return RecordResponse(
            200,
            mime,
            handle,
            size,
            {"Content-Security-Policy": "default-src 'none'; sandbox"},
        )

    def _diag(self, roots, route, params):
        if route == "diag/volumes":
            result = diag.volume_usage({k: str(v) for k, v in roots.items()})
            for row in result["volumes"]:
                row["path"] = row["name"]
            return result | {"basis": "live filesystem" if self.live else "snapshot filesystem"}
        if route not in {
            "diag/streams",
            "diag/stream",
            "diag/incarnations",
            "diag/incarnation",
            "diag/entry",
        }:
            raise views.NotFound("route_not_found")
        if "transcripts" not in roots:
            raise views.NotFound("transcripts_unavailable")
        root = roots["transcripts"]
        transcript = data.contained_file(root, root / "agent_life_transcript.jsonl")
        if transcript is None:
            raise views.NotFound("transcript_unavailable")
        if route == "diag/streams":
            events = data.contained_file(root, root / "events.jsonl")
            return {"streams": diag.streams(transcript, events or os.devnull, now=self.captured_at)}
        if route == "diag/entry":
            row = diag.entry(transcript, int_param(params, "index", required=True))
            if row is None:
                raise views.NotFound("entry_not_found")
            return row
        page = {"offset": int_param(params, "offset", default=0), "limit": limit_param(params, 50)}
        if route == "diag/stream":
            return diag.stream_requests(transcript, params.get("name", "core"), **page)
        if "work" not in roots:
            raise views.NotFound("work_unavailable")
        work = roots["work"]
        if route == "diag/incarnations":
            return {"incarnations": diag.incarnations(transcript, work, now=self.captured_at)}
        life = int_param(params, "life", default=len(data.tombstone_paths(work)) + 1, minimum=1)
        return diag.incarnation_turns(transcript, work, life, now=self.captured_at, **page)

    def _sense(self, root, n):
        frames = sensecam.newest_frames(root)
        statuses = sensecam.feed_status(root)
        feeds = []
        for feed in sorted(set(frames) | set(statuses), key=lambda s: (len(s), s))[:64]:
            frame = frames.get(feed, {})
            name = frame.get("name")
            path = f"{feed}/{name}" if name else None
            url = (
                f"/api/agent/{n}/media?" + urlencode({"root": "sense", "path": path})
                if path
                else None
            )
            epoch = frame.get("captured_epoch")
            feeds.append(
                {
                    "feed": feed,
                    "epoch": epoch,
                    "captured_epoch": epoch,
                    "file": path,
                    "name": name,
                    "url": url,
                    "state": None,
                    "lively": None,
                }
                | statuses.get(feed, {})
            )
        return {
            "feeds": feeds,
            "now": self.captured_at if self.captured_at is not None else time.time(),
            "fresh_seconds": sensecam.FRESH_SECONDS,
        }

    @staticmethod
    def _blog(root, params):
        page = int_param(params, "page", default=1, minimum=1)
        names, truncated = blog.list_posts(root)
        window = blog.paginate(len(names), page)
        if window is None:
            raise views.NotFound("page_not_found")
        start, end, pages = window
        posts = []
        for name in names[start:end]:
            path = "blog/" + name + ".md"
            handle = data.open_contained(root, root / path)
            if handle is None:
                continue
            preview = browse.read_text_preview(handle, cap=blog.POST_READ_BYTES)
            text = preview["content"]
            epoch = blog._stamp_epoch(name)
            stamp = blog._stamp_label(name, epoch)
            posts.append(
                {
                    "name": name,
                    "title": blog.first_heading(text) or stamp,
                    "epoch": epoch,
                    "stamp": stamp,
                    "text": text,
                    "truncated": preview["truncated"],
                    "path": path,
                }
            )
        return {
            "posts": posts,
            "page": page,
            "pages": pages,
            "total": len(names),
            "truncated": truncated,
        }
