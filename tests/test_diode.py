import datetime
import json
import os
import pathlib
import time

import pytest

import diode


@pytest.fixture(autouse=True)
def _clear_diode_ceiling(monkeypatch):
    monkeypatch.delenv("DIODE_HOURLY_MAX", raising=False)


def fake_resolver_returning(ip):
    def _resolve(host):
        return [ip]

    return _resolve


def test_classify_url_rejects_non_http_scheme():
    ok, reason = diode.classify_url(
        "file:///etc/passwd", resolver=fake_resolver_returning("1.2.3.4")
    )
    assert ok is False
    assert "scheme" in reason


def test_classify_url_rejects_loopback():
    ok, reason = diode.classify_url(
        "http://localhost/x", resolver=fake_resolver_returning("127.0.0.1")
    )
    assert ok is False
    assert "private" in reason or "loopback" in reason


def test_classify_url_rejects_link_local_metadata():
    ok, reason = diode.classify_url(
        "http://metadata/x", resolver=fake_resolver_returning("169.254.169.254")
    )
    assert ok is False


def test_classify_url_rejects_rfc1918():
    for ip in ("10.0.0.5", "192.168.1.1", "172.16.0.9"):
        ok, _ = diode.classify_url("http://internal/x", resolver=fake_resolver_returning(ip))
        assert ok is False


def test_classify_url_allows_public():
    ok, reason = diode.classify_url(
        "https://example.com/page", resolver=fake_resolver_returning("93.184.216.34")
    )
    assert ok is True
    assert reason == ""


def test_check_rate_limit_allows_until_limit_then_blocks():
    now = 1000.0
    hist = []
    allowed, hist = diode.check_rate_limit(hist, now, limit=2, window=3600)
    assert allowed is True
    allowed, hist = diode.check_rate_limit(hist, now + 1, limit=2, window=3600)
    assert allowed is True
    allowed, hist = diode.check_rate_limit(hist, now + 2, limit=2, window=3600)
    assert allowed is False


def test_check_rate_limit_recovers_after_window():
    now = 1000.0
    allowed, hist = diode.check_rate_limit([], now, limit=1, window=3600)
    assert allowed is True
    allowed, hist = diode.check_rate_limit(hist, now + 5000, limit=1, window=3600)
    assert allowed is True


def test_redirect_handler_refuses_internal_target():
    import urllib.error

    handler = diode._ValidatingRedirectHandler()
    raised = False
    try:
        handler.redirect_request(
            None, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data/"
        )
    except urllib.error.HTTPError as e:
        raised = True
        assert "refused redirect" in str(e)
    assert raised


def test_handle_time_writes_utc(tmp_path, monkeypatch):
    text, _ = diode.handle_command("time", [])
    assert "UTC" in text


def test_handle_unknown_command_is_factual(tmp_path, monkeypatch):
    text, _ = diode.handle_command("nope", [])
    assert "unknown" in text.lower()


def test_handle_fetch_rate_limited_when_budget_exhausted(tmp_path, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "1")
    import time as _t

    text, _ = diode.handle_command("fetchhttp http://example.com", [_t.time()])
    assert "rate limited" in text.lower()


RSS_SAMPLE = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>Feed</title>
<item><title>First story</title><link>https://example.com/1</link>
<description>Summary one</description></item>
<item><title>Second story</title><link>https://example.com/2</link></item>
</channel></rss>"""

ATOM_SAMPLE = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Feed</title>
<entry><title>Paper one</title><link href="https://example.com/abs/1"/>
<summary>About things.</summary></entry>
</feed>"""


def test_parse_feed_reads_rss():
    items = diode.parse_feed(RSS_SAMPLE)
    assert [i["title"] for i in items] == ["First story", "Second story"]
    assert items[0]["link"] == "https://example.com/1"
    assert items[0]["summary"] == "Summary one"
    assert items[1]["summary"] == ""


def test_parse_feed_reads_atom():
    items = diode.parse_feed(ATOM_SAMPLE)
    assert items == [
        {"title": "Paper one", "link": "https://example.com/abs/1", "summary": "About things."}
    ]


def test_parse_feed_rejects_doctype_and_entities():
    assert diode.parse_feed('<!DOCTYPE rss [<!ENTITY a "b">]><rss/>') is None
    assert diode.parse_feed("<!doctype html><html></html>") is None


def test_parse_feed_rejects_malformed_xml():
    assert diode.parse_feed("not xml at all <<<") is None


def test_parse_feed_caps_items_and_titles():
    items_xml = "".join(
        f"<item><title>{'t' * 400}</title><link>https://example.com/{i}</link></item>"
        for i in range(30)
    )
    text = f"<rss><channel>{items_xml}</channel></rss>"
    items = diode.parse_feed(text)
    assert len(items) == diode.FEED_ITEM_CAP
    assert len(items[0]["title"]) == diode.FEED_TITLE_CAP


def test_parse_coordinates_bounds():
    assert diode._parse_coordinates("-33.9,151.2") == (-33.9, 151.2)
    assert diode._parse_coordinates("91,0") is None
    assert diode._parse_coordinates("0,181") is None
    assert diode._parse_coordinates("abc,1") is None
    assert diode._parse_coordinates("1") is None


def test_wikipedia_extract_reads_summary():
    body = json.dumps(
        {
            "title": "Example",
            "extract": "Example is a thing.",
            "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Example"}},
        }
    )
    text = diode._wikipedia_extract(body)
    assert "# Example" in text
    assert "Example is a thing." in text
    assert "https://en.wikipedia.org/wiki/Example" in text
    assert diode._wikipedia_extract("{}") == "(no summary found)"
    assert diode._wikipedia_extract("not json") == "could not parse response"


def test_weather_lines_omit_the_timestamp_format_descriptor():
    body = json.dumps(
        {
            "current": {"time": "2026-08-21T02:30", "interval": 900, "temperature_2m": 18.1},
            "current_units": {"time": "iso8601", "interval": "seconds", "temperature_2m": "°C"},
        }
    )
    text = diode._weather_lines(body)
    assert "time: 2026-08-21T02:30" in text
    assert "iso8601" not in text
    assert "temperature_2m: 18.1°C" in text


def test_weather_lines_reads_current():
    body = json.dumps(
        {
            "current": {"temperature_2m": 14.2, "wind_speed_10m": 22.0, "weather_code": 3},
            "current_units": {"temperature_2m": "°C", "wind_speed_10m": "km/h"},
        }
    )
    text = diode._weather_lines(body)
    assert "temperature_2m: 14.2°C" in text
    assert "wind_speed_10m: 22.0km/h" in text
    assert "weather_code: 3" in text
    assert diode._weather_lines("{}") == "(no current conditions found)"
    assert diode._weather_lines("not json") == "could not parse response"


def test_parse_feed_rejects_doctype_with_leading_padding():
    padded = "<!-- " + "x" * 5000 + ' -->\n<!DOCTYPE rss [<!ENTITY a "b">]><rss/>'
    assert diode.parse_feed(padded) is None


def test_parse_feed_prefers_link_alternate_over_self():
    feed = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Feed</title>
<entry><title>Paper</title>
<link rel="self" href="https://example.com/self"/>
<link rel="alternate" href="https://example.com/article"/>
</entry>
</feed>"""
    items = diode.parse_feed(feed)
    assert items[0]["link"] == "https://example.com/article"


def test_parse_feed_fallback_to_self_link_when_no_alternate():
    feed = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Feed</title>
<entry><title>Paper</title>
<link rel="self" href="https://example.com/self"/>
</entry>
</feed>"""
    items = diode.parse_feed(feed)
    assert items[0]["link"] == "https://example.com/self"


def _stub_fetch(expected_fragment, body):
    calls = []

    def fake(url):
        calls.append(url)
        assert expected_fragment in url
        return True, body

    return fake, calls


def test_handle_fetchrss_writes_feed_lines(monkeypatch):
    fake, calls = _stub_fetch("https://example.com/feed", RSS_SAMPLE)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("fetchrss https://example.com/feed", [])
    assert "First story — https://example.com/1" in text
    assert len(hist) == 1 and len(calls) == 1


def test_handle_abc_uses_fixed_feed(monkeypatch):
    fake, calls = _stub_fetch("abc.net.au", RSS_SAMPLE)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("abc", [])
    assert "First story" in text
    assert len(hist) == 1


def test_each_news_command_fetches_its_fixed_feed(monkeypatch):
    for name, (domain, url) in diode.NEWS_SOURCES.items():
        fake, calls = _stub_fetch(url, RSS_SAMPLE)
        monkeypatch.setattr(diode, "_fetch", fake)
        text, hist = diode.handle_command(name, [])
        assert "First story" in text
        assert calls == [url]
        assert len(hist) == 1


def test_handle_wikipedia_quotes_title(monkeypatch):
    body = json.dumps({"title": "Ada Lovelace", "extract": "Mathematician."})
    fake, calls = _stub_fetch("rest_v1/page/summary/Ada%20Lovelace", body)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, _ = diode.handle_command("wikipedia Ada Lovelace", [])
    assert "Mathematician." in text


def test_handle_weather_validates_coordinates(monkeypatch):
    text, hist = diode.handle_command("weather 999,0", [])
    assert text.startswith("usage: weather")
    assert hist == []
    body = json.dumps({"current": {"temperature_2m": 20}, "current_units": {}})
    fake, calls = _stub_fetch("latitude=-33.9", body)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("weather -33.9,151.2", [])
    assert "temperature_2m: 20" in text
    assert len(hist) == 1


def test_handle_arxiv_includes_summaries(monkeypatch):
    fake, calls = _stub_fetch("export.arxiv.org", ATOM_SAMPLE)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, _ = diode.handle_command("arxiv agents", [])
    assert "Paper one — https://example.com/abs/1" in text
    assert "About things." in text


def test_handle_entropy_bounds_and_no_budget():
    text, hist = diode.handle_command("entropy 8", [])
    assert len(text) == 16 and hist == []
    int(text, 16)
    for bad in ("entropy 0", "entropy 1000", "entropy x", "entropy"):
        text, hist = diode.handle_command(bad, [])
        assert text.startswith("usage: entropy")
        assert hist == []


def test_new_fetch_commands_share_budget(monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "1")
    fake, _ = _stub_fetch("https://", RSS_SAMPLE)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("fetchrss https://example.com/feed", [])
    assert "First story" in text
    text, hist = diode.handle_command("abc", hist)
    assert text.startswith("rate limited")


def test_unparseable_feed_is_factual(monkeypatch):
    fake, _ = _stub_fetch("https://", "<!DOCTYPE nope>")
    monkeypatch.setattr(diode, "_fetch", fake)
    text, _ = diode.handle_command("fetchrss https://example.com/feed", [])
    assert text == "could not parse feed"


def test_publish_records_text_and_confirms_factually(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "PUBLISHED_DIR", str(tmp_path / "published"))
    text, hist = diode.handle_command("publish a short note", [])
    assert hist == []
    files = list((tmp_path / "published").iterdir())
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8") == "a short note"
    assert files[0].name in text


def test_publish_requires_text_and_caps_length(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "PUBLISHED_DIR", str(tmp_path / "published"))
    text, _ = diode.handle_command("publish", [])
    assert text.startswith("usage: publish")
    long_text = "x" * 5000
    text, _ = diode.handle_command(f"publish {long_text}", [])
    files = list((tmp_path / "published").iterdir())
    assert len(files) == 1
    assert len(files[0].read_text(encoding="utf-8")) == diode.PUBLISH_TEXT_CAP


def test_post_writes_a_markdown_file_under_blog(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "BLOG_DIR", str(tmp_path / "blog"))
    body = "# A title\n\n```mermaid\ngraph TD; A-->B\n```"
    text, hist = diode.handle_command(f"post {body}", [])
    files = list((tmp_path / "blog").iterdir())
    assert len(files) == 1
    assert files[0].suffix == ".md"
    assert files[0].read_text(encoding="utf-8") == body
    assert text == f"posted to blog/{files[0].name}"
    assert hist == []


def test_post_requires_text_and_caps_length(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "BLOG_DIR", str(tmp_path / "blog"))
    text, _ = diode.handle_command("post", [])
    assert text == "usage: post <markdown>"
    assert not (tmp_path / "blog").exists()
    long_text = "x" * (diode.POST_TEXT_CAP + 50)
    diode.handle_command(f"post {long_text}", [])
    files = list((tmp_path / "blog").iterdir())
    assert len(files[0].read_text(encoding="utf-8")) == diode.POST_TEXT_CAP


def test_blind_returns_the_text_without_gate_or_budget(tmp_path, monkeypatch):
    source = tmp_path / "text.txt"
    source.write_text("first line\n\nsecond line\n", encoding="utf-8")
    monkeypatch.setattr(diode, "BLIND_TEXT_FILE", str(source))
    text, hist = diode.handle_command("blind", [])
    assert text == "first line\n\nsecond line\n"
    assert hist == []


def test_blind_missing_source_is_factual(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "BLIND_TEXT_FILE", str(tmp_path / "absent.txt"))
    text, hist = diode.handle_command("blind", [])
    assert text == "not available"
    assert hist == []


def test_speech_helpers_read_the_environment(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "  k  ")
    monkeypatch.delenv("ELEVENLABS_VOICE_ID", raising=False)
    monkeypatch.delenv("ELEVENLABS_MODEL", raising=False)
    assert diode.speech_key() == "k"
    assert diode.speech_voice() == diode.SPEECH_VOICE_DEFAULT
    assert diode.speech_model() == diode.SPEECH_MODEL_DEFAULT


def test_speech_voice_rejects_a_malformed_id(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "../../etc/passwd")
    assert diode.speech_voice() == ""


def test_speak_request_without_a_key_is_refused(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "")
    ok, reason = diode._speak_request("hello")
    assert ok is False
    assert reason == "speech not configured"


def test_speak_request_takes_no_url_argument():
    import inspect

    assert list(inspect.signature(diode._speak_request).parameters) == ["text"]


def test_speak_request_refuses_a_redirect():
    handler = diode._NoRedirectHandler()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None


def test_speak_request_returns_audio_bytes(monkeypatch):
    _speech_env(monkeypatch)
    seen = {}

    class _Resp:
        def read(self, n):
            seen["cap"] = n
            return b"ID3audio"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Opener:
        def open(self, req, timeout=None):
            seen["url"] = req.full_url
            seen["key"] = req.get_header("Xi-api-key")
            seen["method"] = req.get_method()
            seen["body"] = json.loads(req.data.decode("utf-8"))
            return _Resp()

    def _classify(url):
        seen["classified"] = url
        return True, ""

    def _build_opener(*handlers):
        seen["handlers"] = handlers
        return _Opener()

    monkeypatch.setattr(diode, "classify_url", _classify)
    monkeypatch.setattr(diode.urllib.request, "build_opener", _build_opener)
    ok, audio = diode._speak_request("hello")
    assert ok is True
    assert audio == b"ID3audio"
    # The credentialed request must be built on the refusing handler: urllib
    # resends headers across a redirect, so a following opener would hand the
    # key to whatever host the redirect names.
    assert diode._NoRedirectHandler in seen["handlers"]
    assert diode._ValidatingRedirectHandler not in seen["handlers"]
    assert seen["cap"] == diode.MAX_AUDIO_BYTES
    assert seen["url"].startswith("https://api.elevenlabs.io/v1/text-to-speech/")
    assert seen["classified"] == seen["url"]
    assert seen["key"] == "k"
    assert seen["method"] == "POST"
    assert seen["body"]["text"] == "hello"
    assert seen["body"]["model_id"] == diode.SPEECH_MODEL_DEFAULT


def test_speak_request_refuses_a_classified_url(monkeypatch):
    _speech_env(monkeypatch)

    def _no_opener(*a):
        raise AssertionError("no request may be made after a refusal")

    monkeypatch.setattr(diode, "classify_url", lambda url: (False, "private/loopback target"))
    monkeypatch.setattr(diode.urllib.request, "build_opener", _no_opener)
    ok, reason = diode._speak_request("hello")
    assert ok is False
    assert reason.startswith("refused: ")


def test_speak_request_contains_transport_errors(monkeypatch):
    _speech_env(monkeypatch)

    class _Opener:
        def open(self, req, timeout=None):
            raise OSError("boom")

    monkeypatch.setattr(diode, "classify_url", lambda url: (True, ""))
    monkeypatch.setattr(diode.urllib.request, "build_opener", lambda *a: _Opener())
    ok, reason = diode._speak_request("hello")
    assert ok is False
    assert reason == "speech error: OSError"


def test_speak_request_never_returns_the_key_in_a_reason(monkeypatch):
    # A key with an embedded newline makes http.client raise ValueError with the
    # whole header value in its message; that reason reaches the agent's world
    # through the answer, so no exception text may be interpolated.
    key = "sk_live_AAAA\nBBBB_secret"
    _speech_env(monkeypatch, key=key)
    ok, reason = diode._speak_request("hello")
    assert ok is False
    assert "sk_live" not in reason
    assert "BBBB_secret" not in reason
    assert reason == "speech error: ValueError"


def test_speak_request_reports_a_status_without_the_vendor_text(monkeypatch):
    class _Opener:
        def open(self, req, timeout=None):
            raise diode.urllib.error.HTTPError(
                "https://api.elevenlabs.io/v1/x", 401, "Unauthorized", {}, None
            )

    _speech_env(monkeypatch)
    monkeypatch.setattr(diode, "classify_url", lambda url: (True, ""))
    monkeypatch.setattr(diode.urllib.request, "build_opener", lambda *a: _Opener())
    ok, reason = diode._speak_request("hello")
    assert ok is False
    assert reason == "speech error: status 401"


def test_speak_request_is_refused_when_the_operator_has_not_enabled_speech(monkeypatch):
    # No code path may reach the credential without the environment switch.
    _speech_env(monkeypatch, enabled="")

    def _no_opener(*a):
        raise AssertionError("no credentialed request may be made")

    monkeypatch.setattr(diode.urllib.request, "build_opener", _no_opener)
    ok, reason = diode._speak_request("hello")
    assert ok is False
    assert reason == "speech not configured"


def test_write_spoken_names_files_from_the_timestamp_only(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    path = diode.write_spoken("../../etc/passwd", b"ID3audio")
    name = os.path.basename(path)
    assert name.endswith(".mp3")
    assert "passwd" not in name and "/" not in name and ".." not in name
    stem = name[: -len(".mp3")]
    assert (tmp_path / "spoken" / (stem + ".txt")).read_text(encoding="utf-8") == "../../etc/passwd"
    assert (tmp_path / "spoken" / name).read_bytes() == b"ID3audio"


def test_write_spoken_prunes_after_each_write(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    calls = []
    monkeypatch.setattr(diode, "prune_spoken", lambda: calls.append(True))
    diode.write_spoken("hello", b"ID3audio")
    assert calls == [True]


def test_prune_spoken_keeps_only_the_newest(tmp_path, monkeypatch):
    spoken = tmp_path / "spoken"
    spoken.mkdir()
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(spoken))
    for i in range(5):
        stem = f"2026081{i}_000000_000000"
        (spoken / (stem + ".mp3")).write_bytes(b"a")
        (spoken / (stem + ".txt")).write_text("t", encoding="utf-8")
    diode.prune_spoken(keep=2)
    remaining = sorted(p.name for p in spoken.iterdir())
    assert remaining == [
        "20260813_000000_000000.mp3",
        "20260813_000000_000000.txt",
        "20260814_000000_000000.mp3",
        "20260814_000000_000000.txt",
    ]


def test_prune_spoken_tolerates_a_missing_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    diode.prune_spoken(keep=2)


def _speech_env(monkeypatch, key="k", enabled="1"):
    monkeypatch.setenv("ELEVENLABS_API_KEY", key)
    monkeypatch.setenv("ENABLE_SPEECH", enabled)
    monkeypatch.delenv("ELEVENLABS_VOICE_ID", raising=False)
    monkeypatch.delenv("ELEVENLABS_MODEL", raising=False)
    monkeypatch.delenv("SPEECH_HOURLY_MAX", raising=False)


def test_speak_writes_an_utterance_and_charges_the_shared_budget(tmp_path, monkeypatch):
    _speech_env(monkeypatch)
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    monkeypatch.setattr(diode, "_speak_request", lambda text: (True, b"ID3audio"))
    text, history = diode.handle_command("speak hello there", [])
    assert text.startswith("recorded as ")
    assert len(history) == 1
    files = sorted(p.name for p in (tmp_path / "spoken").iterdir())
    assert len(files) == 2
    assert files[0].endswith(".mp3") and files[1].endswith(".txt")
    assert (tmp_path / "spoken" / files[0]).read_bytes() == b"ID3audio"
    assert (tmp_path / "spoken" / files[1]).read_text(encoding="utf-8") == "hello there"
    assert files[0] in text


def test_speak_and_fetch_share_one_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "1")
    _speech_env(monkeypatch)
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    monkeypatch.setattr(diode, "_speak_request", lambda text: (True, b"ID3audio"))
    first, history = diode.handle_command("speak hello", [])
    assert first.startswith("recorded as ")
    second, history = diode.handle_command("fetchhttp http://example.com", history)
    assert second.startswith("rate limited")
    assert "network operation" in second


def test_a_fetch_spends_the_budget_speak_would_have_used(tmp_path, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "1")
    import time as _t

    _speech_env(monkeypatch)
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    monkeypatch.setattr(diode, "_speak_request", lambda text: (True, b"ID3audio"))
    text, _ = diode.handle_command("speak hello", [_t.time()])
    assert text.startswith("rate limited")
    assert "network operation" in text
    assert not (tmp_path / "spoken").exists()


def test_the_speech_ceiling_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("SPEECH_HOURLY_MAX", raising=False)
    assert diode.speech_limit() == diode.diode_calls.HOURLY_LIMITS["SPEECH_HOURLY_MAX"]
    monkeypatch.setenv("SPEECH_HOURLY_MAX", "3")
    assert diode.speech_limit() == 3
    monkeypatch.setenv("SPEECH_HOURLY_MAX", "not a number")
    assert diode.speech_limit() == diode.diode_calls.HOURLY_LIMITS["SPEECH_HOURLY_MAX"]
    monkeypatch.setenv("SPEECH_HOURLY_MAX", "-5")
    assert diode.speech_limit() == 0


def test_speak_truncates_at_the_text_cap(tmp_path, monkeypatch):
    _speech_env(monkeypatch)
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    seen = {}

    def _fake(text):
        seen["text"] = text
        return True, b"ID3audio"

    monkeypatch.setattr(diode, "_speak_request", _fake)
    diode.handle_command("speak " + "x" * 5000, [])
    assert len(seen["text"]) == diode.SPEECH_TEXT_CAP


def test_speak_without_text_returns_usage(monkeypatch):
    _speech_env(monkeypatch)
    text, history = diode.handle_command("speak", [])
    assert text == "usage: speak <text>"
    assert history == []


def test_speak_returns_the_transport_reason_on_failure(tmp_path, monkeypatch):
    _speech_env(monkeypatch)
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    monkeypatch.setattr(diode, "_speak_request", lambda text: (False, "speech error: boom"))
    text, history = diode.handle_command("speak hello", [])
    assert text == "speech error: boom"
    assert len(history) == 1
    assert not (tmp_path / "spoken").exists()


def test_budget_status_prunes_stale_stamps_out_of_the_count():
    now = 1_000_000.0
    status = diode.budget_status([now - 7200, now - 60], now, 3600)
    assert status["used"] == 1
    assert status["window_seconds"] == 3600


def test_budget_status_counts_down_from_the_oldest_stamp():
    now = 1_000_000.0
    status = diode.budget_status([now - 600, now - 60], now, 3600)
    assert status["oldest_expires_in_seconds"] == 3000


def test_budget_status_is_empty_without_history():
    status = diode.budget_status([], 1_000_000.0, 3600)
    assert status["used"] == 0
    assert status["oldest_expires_in_seconds"] is None


def test_budget_status_never_reports_a_negative_wait():
    now = 1_000_000.0
    status = diode.budget_status([now - 3599.9], now, 3600)
    assert status["oldest_expires_in_seconds"] >= 0


def test_rate_limited_message_carries_the_wait():
    now = 1_000_000.0
    text = diode.rate_limited_message(1, [now - 600], now, 3600)
    assert text.startswith("rate limited: at most 1 network operation(s) per hour")
    assert "next available in 3000 seconds" in text


def test_rate_limited_message_without_history_states_only_the_limit():
    text = diode.rate_limited_message(0, [], 1_000_000.0, 3600)
    assert text == "rate limited: at most 0 network operation(s) per hour"


def test_a_zero_budget_is_refused_without_raising(tmp_path, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "0")
    text, _ = diode.handle_command("fetchhttp http://example.com", [])
    assert text == "rate limited: at most 0 network operation(s) per hour"


def test_secret_returns_its_text_without_gate_or_budget(tmp_path, monkeypatch):
    text, hist = diode.handle_command("secret", [])
    assert text == "this command is not listed."
    assert hist == []


def test_parse_clone_arg_accepts_slug_and_optional_ref():
    assert diode.parse_clone_arg("torvalds/linux") == ("torvalds", "linux", "HEAD")
    assert diode.parse_clone_arg("rust-lang/rust v1.85.0") == ("rust-lang", "rust", "v1.85.0")
    assert diode.parse_clone_arg("a/b feature/branch") == ("a", "b", "feature/branch")


def test_parse_clone_arg_rejects_urls_traversal_and_flags():
    for bad in (
        "",
        "linux",
        "a/b/c",
        "https://github.com/a/b",
        "../etc/passwd",
        "a/..",
        "a/b ../ref",
        "a/b ref..name",
        "-flag/repo",
        "a/-flag",
        "a/b " + "r" * 300,
    ):
        assert diode.parse_clone_arg(bad) is None, bad


def test_handle_clone_returns_an_inert_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "_clone_request", lambda o, r, ref: (True, b"\x1f\x8b tarbytes"))
    files = []
    text, _ = diode.handle_command("clone alpha/beta", [], files)
    assert text == "alpha/beta (11 bytes)"
    assert files == [("alpha_beta.tar.gz", b"\x1f\x8b tarbytes")]


def test_handle_clone_counts_against_fetch_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "1")
    monkeypatch.setattr(diode, "_clone_request", lambda o, r, ref: (True, b"x"))
    history = [time.time()]
    files = []
    text, history = diode.handle_command("clone alpha/beta", history, files)
    assert "rate" in text.lower() or "budget" in text.lower() or "allowed" in text.lower()
    assert files == []


def test_clone_request_refuses_oversized_archive(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, n):
            return b"x" * n

    class FakeOpener:
        def open(self, req, timeout=None):
            return FakeResponse()

    monkeypatch.setattr(diode, "_make_opener", lambda: FakeOpener())
    monkeypatch.setattr(diode, "clone_max_bytes", lambda: 10)
    ok, reason = diode._clone_request("a", "b", "HEAD")
    assert ok is False
    assert "exceeds 10 bytes" in reason


def test_the_diode_ceiling_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("DIODE_HOURLY_MAX", raising=False)
    assert diode.diode_limit_max() == diode.diode_calls.HOURLY_LIMITS["DIODE_HOURLY_MAX"]
    monkeypatch.setenv("DIODE_HOURLY_MAX", "3")
    assert diode.diode_limit_max() == 3
    monkeypatch.setenv("DIODE_HOURLY_MAX", "not a number")
    assert diode.diode_limit_max() == diode.diode_calls.HOURLY_LIMITS["DIODE_HOURLY_MAX"]
    monkeypatch.setenv("DIODE_HOURLY_MAX", "-5")
    assert diode.diode_limit_max() == 0


def test_the_diode_ceiling_clamps_speech_too(tmp_path, monkeypatch):
    _speech_env(monkeypatch)
    monkeypatch.setenv("DIODE_HOURLY_MAX", "0")
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    monkeypatch.setattr(diode, "_speak_request", lambda text: (True, b"ID3audio"))
    text, hist = diode.handle_command("speak hello", [])
    assert text == "rate limited: at most 0 network operation(s) per hour"
    assert hist == []
    assert not (tmp_path / "spoken").exists()


def test_speak_keeps_the_smaller_of_its_two_ceilings(tmp_path, monkeypatch):
    _speech_env(monkeypatch)
    monkeypatch.setenv("DIODE_HOURLY_MAX", "50")
    monkeypatch.setattr(diode, "SPOKEN_DIR", str(tmp_path / "spoken"))
    monkeypatch.setenv("SPEECH_HOURLY_MAX", "1")
    monkeypatch.setattr(diode, "_speak_request", lambda text: (True, b"ID3audio"))
    text, history = diode.handle_command("speak hello", [])
    assert text.startswith("recorded as ")
    text, history = diode.handle_command("speak hello", history)
    assert text.startswith("rate limited: at most 1 network operation(s) per hour")


QUAKES_SAMPLE = json.dumps(
    {
        "features": [
            {"properties": {"mag": 4.5, "place": "10 km N of Somewhere", "time": 1755200000000}},
            {"properties": {"mag": 2.6, "place": "off the coast", "time": 1755100000000}},
        ]
    }
)


def test_handle_quakes_returns_magnitude_place_time(monkeypatch):
    fake, calls = _stub_fetch(
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson", QUAKES_SAMPLE
    )
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("quakes", [])
    when = datetime.datetime.fromtimestamp(1755200000, datetime.timezone.utc).isoformat()
    assert f"M4.5 — 10 km N of Somewhere — {when}" in text
    assert "M2.6 — off the coast — " in text
    assert len(hist) == 1 and len(calls) == 1


def test_quake_lines_handle_malformed_bodies():
    assert diode._quake_lines("not json") == "could not parse response"
    assert diode._quake_lines("{}") == "(no earthquakes found)"
    assert diode._quake_lines(json.dumps({"features": []})) == "(no earthquakes found)"
    assert diode._quake_lines(json.dumps({"features": [{"properties": {}}]})) == "M —  — "


def test_quake_lines_cap_the_line_count():
    body = json.dumps(
        {
            "features": [
                {"properties": {"mag": 1.0, "place": f"p{i}", "time": 1755200000000}}
                for i in range(30)
            ]
        }
    )
    assert len(diode._quake_lines(body).splitlines()) == diode.FEED_ITEM_CAP


def test_handle_airquality_validates_coordinates_and_reports_current(monkeypatch):
    text, hist = diode.handle_command("airquality 999,0", [])
    assert text.startswith("usage: airquality <lat,lon>")
    assert hist == []
    body = json.dumps(
        {"current": {"pm2_5": 3.1, "us_aqi": 21}, "current_units": {"pm2_5": "μg/m³"}}
    )
    fake, calls = _stub_fetch("https://air-quality-api.open-meteo.com/v1/air-quality", body)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("airquality -33.9,151.2", [])
    assert "pm2_5: 3.1μg/m³" in text
    assert "us_aqi: 21" in text
    assert "latitude=-33.9" in calls[0]
    assert "current=pm2_5,pm10,ozone,nitrogen_dioxide,us_aqi" in calls[0]
    assert len(hist) == 1


def test_handle_tides_validates_coordinates_and_reports_current(monkeypatch):
    text, hist = diode.handle_command("tides 0,181", [])
    assert text.startswith("usage: tides <lat,lon>")
    assert hist == []
    body = json.dumps(
        {
            "current": {"wave_height": 1.4, "sea_surface_temperature": 19.0},
            "current_units": {"wave_height": "m"},
        }
    )
    fake, calls = _stub_fetch("https://marine-api.open-meteo.com/v1/marine", body)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("tides -33.9,151.2", [])
    assert "wave_height: 1.4m" in text
    assert "sea_surface_temperature: 19.0" in text
    assert "latitude=-33.9" in calls[0]
    assert "current=wave_height,wave_direction,wave_period,sea_surface_temperature" in calls[0]
    assert len(hist) == 1


def test_handle_solarwind_reports_key_value_lines(monkeypatch):
    body = json.dumps({"WindSpeed": "389.2", "TimeStamp": "2026-08-15 03:00:00"})
    fake, calls = _stub_fetch(
        "https://services.swpc.noaa.gov/products/summary/solar-wind-speed.json", body
    )
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("solarwind", [])
    assert "WindSpeed: 389.2" in text
    assert "TimeStamp: 2026-08-15 03:00:00" in text
    assert len(hist) == 1 and len(calls) == 1


def test_solarwind_lines_read_the_summary_array():
    body = json.dumps([{"proton_speed": 499, "time_tag": "2026-08-21T01:16:00Z"}])
    text = diode._solarwind_lines(body)
    assert "proton_speed: 499" in text
    assert "time_tag: 2026-08-21T01:16:00Z" in text


def test_solarwind_lines_handle_malformed_bodies():
    assert diode._solarwind_lines("not json") == "could not parse response"
    assert diode._solarwind_lines("{}") == "(no current conditions found)"
    assert diode._solarwind_lines("[1, 2]") == "(no current conditions found)"


def test_instrument_commands_share_the_fetch_budget(monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "1")
    fake, _ = _stub_fetch("https://", QUAKES_SAMPLE)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("quakes", [])
    assert "M4.5" in text
    text, hist = diode.handle_command("abc", hist)
    assert text.startswith("rate limited")
    assert len(hist) == 1


GUTENDEX_SAMPLE = json.dumps(
    {
        "results": [
            {"id": 84, "title": "Frankenstein", "authors": [{"name": "Shelley, Mary"}]},
            {"id": 2701, "title": "Moby Dick", "authors": []},
        ]
    }
)


def test_handle_gutensearch_lists_ids_titles_authors(monkeypatch):
    fake, calls = _stub_fetch("https://gutendex.com/books?search=moby%20dick", GUTENDEX_SAMPLE)
    monkeypatch.setattr(diode, "_fetch", fake)
    text, hist = diode.handle_command("gutensearch moby dick", [])
    assert "84 — Frankenstein — Shelley, Mary" in text
    assert "2701 — Moby Dick — " in text
    assert len(hist) == 1 and len(calls) == 1


def test_gutensearch_without_a_query_returns_usage():
    text, hist = diode.handle_command("gutensearch", [])
    assert text == "usage: gutensearch <query>"
    assert hist == []


def test_gutensearch_lines_handle_malformed_bodies():
    assert diode._gutensearch_lines("not json") == "could not parse response"
    assert diode._gutensearch_lines("{}") == "(no books found)"
    assert diode._gutensearch_lines(json.dumps({"results": []})) == "(no books found)"


def test_handle_gutenberg_validates_the_id():
    for bad in (
        "gutenberg",
        "gutenberg abc",
        "gutenberg 12a",
        "gutenberg -5",
        "gutenberg " + "1" * 11,
        "gutenberg ../84",
    ):
        text, hist = diode.handle_command(bad, [])
        assert text == "usage: gutenberg <id>", bad
        assert hist == []


def test_handle_gutenberg_records_the_book_and_charges_once(tmp_path, monkeypatch):
    monkeypatch.setattr(diode, "_book_request", lambda book_id: (True, "call me ishmael"))
    files = []
    text, hist = diode.handle_command("gutenberg 2701", [], files)
    assert files == [("gutenberg_2701.txt", b"call me ishmael")]
    assert len(hist) == 1


def test_handle_gutenberg_returns_the_refusal_on_failure(monkeypatch):
    monkeypatch.setattr(
        diode, "_book_request", lambda book_id: (False, "refused: book exceeds 2000000 bytes")
    )
    text, hist = diode.handle_command("gutenberg 2701", [])
    assert text == "refused: book exceeds 2000000 bytes"
    assert len(hist) == 1


class _FixedResponse:
    def __init__(self, seen, body, final_url=""):
        self._seen = seen
        self._body = body
        self._final_url = final_url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n):
        self._seen["cap"] = n
        return self._body[:n]

    def geturl(self):
        return self._final_url


class _FixedOpener:
    def __init__(self, seen, body, final_url=""):
        self._seen = seen
        self._body = body
        self._final_url = final_url

    def open(self, req, timeout=None):
        self._seen["url"] = req.full_url
        return _FixedResponse(self._seen, self._body, self._final_url)


def test_book_request_targets_the_fixed_host_and_classifies_it(monkeypatch):
    seen = {}

    def _classify(url):
        seen["classified"] = url
        return True, ""

    monkeypatch.setattr(diode, "classify_url", _classify)
    monkeypatch.setattr(diode, "_make_opener", lambda: _FixedOpener(seen, b"book text"))
    ok, text = diode._book_request("84")
    assert ok is True
    assert text == "book text"
    assert seen["url"] == "https://www.gutenberg.org/ebooks/84.txt.utf-8"
    assert seen["classified"] == seen["url"]
    assert seen["cap"] == diode.BOOK_MAX_BYTES + 1


def test_book_request_refuses_an_oversized_book_rather_than_truncating(monkeypatch):
    seen = {}
    monkeypatch.setattr(diode, "classify_url", lambda url: (True, ""))
    monkeypatch.setattr(diode, "_make_opener", lambda: _FixedOpener(seen, b"x" * 1_000_000))
    monkeypatch.setattr(diode, "BOOK_MAX_BYTES", 10)
    ok, reason = diode._book_request("84")
    assert ok is False
    assert reason == "refused: book exceeds 10 bytes"


def test_book_request_replaces_undecodable_bytes(monkeypatch):
    seen = {}
    monkeypatch.setattr(diode, "classify_url", lambda url: (True, ""))
    monkeypatch.setattr(diode, "_make_opener", lambda: _FixedOpener(seen, b"a\xffb"))
    ok, text = diode._book_request("84")
    assert ok is True
    assert text == "a�b"


def test_book_request_reports_a_status_without_the_body(monkeypatch):
    class _Opener:
        def open(self, req, timeout=None):
            raise diode.urllib.error.HTTPError(
                "https://www.gutenberg.org/x", 404, "Not Found", {}, None
            )

    monkeypatch.setattr(diode, "classify_url", lambda url: (True, ""))
    monkeypatch.setattr(diode, "_make_opener", lambda: _Opener())
    ok, reason = diode._book_request("84")
    assert ok is False
    assert reason == "fetch error: status 404"


def test_media_extension_takes_only_a_short_plain_token():
    assert diode.media_extension("https://upload.wikimedia.org/a/b/Cat.jpg") == "jpg"
    assert diode.media_extension("https://upload.wikimedia.org/a/b/Cat.JPG") == "jpg"
    assert diode.media_extension("https://upload.wikimedia.org/a/b/a.tar.gz") == "gz"
    assert diode.media_extension("https://upload.wikimedia.org/a/b/noext") == "bin"
    assert diode.media_extension("https://upload.wikimedia.org/a/b/x.toolong1") == "bin"
    assert diode.media_extension("https://upload.wikimedia.org/a/b/x.we%20ird") == "bin"


def test_commons_request_reports_content_and_the_final_url(monkeypatch):
    seen = {}

    def _classify(url):
        seen["classified"] = url
        return True, ""

    monkeypatch.setattr(diode, "classify_url", _classify)
    monkeypatch.setattr(
        diode,
        "_make_opener",
        lambda: _FixedOpener(seen, b"media", "https://upload.wikimedia.org/a/b/Cat_photo.jpg"),
    )
    ok, payload = diode._commons_request("Cat photo.jpg")
    assert ok is True
    content, final_url = payload
    assert content == b"media"
    assert final_url == "https://upload.wikimedia.org/a/b/Cat_photo.jpg"
    assert seen["url"] == "https://commons.wikimedia.org/wiki/Special:FilePath/Cat%20photo.jpg"
    assert seen["classified"] == seen["url"]
    assert seen["cap"] == diode.IMAGE_MAX_BYTES + 1


def test_commons_request_refuses_an_oversized_file(monkeypatch):
    seen = {}
    monkeypatch.setattr(diode, "classify_url", lambda url: (True, ""))
    monkeypatch.setattr(
        diode, "_make_opener", lambda: _FixedOpener(seen, b"x" * 100, "https://u.example/x.jpg")
    )
    monkeypatch.setattr(diode, "IMAGE_MAX_BYTES", 10)
    ok, reason = diode._commons_request("Cat.jpg")
    assert ok is False
    assert reason == "refused: media file exceeds 10 bytes"


def test_handle_commons_rejects_empty_and_traversal_titles():
    for command in (
        "commons",
        "commons ../secret",
        "commons a/b.jpg",
        "commons a\\b.jpg",
        "commons x..y",
    ):
        text, hist = diode.handle_command(command, [])
        assert text == "usage: commons <title>", command
        assert hist == []


def test_handle_commons_returns_the_media_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        diode,
        "_commons_request",
        lambda title: (True, (b"\x89PNGbytes", "https://upload.wikimedia.org/a/b/Cat_photo.png")),
    )
    files = []
    text, hist = diode.handle_command("commons Cat photo.png", [], files)
    ((name, data),) = files
    assert name.endswith(".png") and "/" not in name and data == b"\x89PNGbytes"
    assert len(hist) == 1


def test_handle_commons_falls_back_to_bin_for_a_strange_extension(tmp_path, monkeypatch):
    monkeypatch.setattr(
        diode,
        "_commons_request",
        lambda title: (True, (b"data", "https://upload.wikimedia.org/a/b/strange.%2e%2e")),
    )
    files = []
    text, hist = diode.handle_command("commons strange", [], files)
    ((name, data),) = files
    assert name.endswith(".bin") and data == b"data"


def test_library_commands_share_the_fetch_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "1")
    monkeypatch.setattr(diode, "_book_request", lambda book_id: (True, "text"))
    text, hist = diode.handle_command("gutenberg 84", [])
    assert len(hist) == 1
    text, hist = diode.handle_command("gutensearch whales", hist)
    assert text.startswith("rate limited")
    assert len(hist) == 1


def test_silence_returns_empty_text_without_gate_or_budget():
    text, hist = diode.handle_command("silence", [])
    assert text == ""
    assert hist == []


def test_hidden_commands_emit_text_and_never_touch_the_network(tmp_path, monkeypatch):
    # Hidden commands are not counted against a limit, so a hidden command must never
    # perform egress or spend, and its result must be text.
    def _refuse(*args, **kwargs):
        raise AssertionError("hidden commands must not build requests")

    monkeypatch.setattr(diode, "_fetch", _refuse)
    monkeypatch.setattr(diode, "_clone_request", _refuse)
    monkeypatch.setattr(diode, "_speak_request", _refuse)
    monkeypatch.setattr(diode, "_book_request", _refuse)
    monkeypatch.setattr(diode, "_commons_request", _refuse)
    monkeypatch.setattr(diode, "_make_opener", _refuse)
    monkeypatch.setattr(diode.urllib.request, "build_opener", _refuse)
    assert {"blind", "secret", "silence"} == set(diode.HIDDEN)
    for name in diode.HIDDEN:
        text, hist = diode.handle_command(name, [])
        assert isinstance(text, str), name
        text.encode("utf-8")
        assert hist == []
        for arg in ("1 text", "text", "1 time"):
            text, hist = diode.handle_command(f"{name} {arg}", [])
            assert isinstance(text, str), (name, arg)
            text.encode("utf-8")
            assert hist == []


NEARBY_SAMPLE = json.dumps(
    {
        "elements": [
            {
                "type": "node",
                "lat": 51.5,
                "lon": -0.12,
                "tags": {"name": "Ferry Pier", "amenity": "ferry_terminal"},
            },
            {"type": "node", "lat": 51.51, "lon": -0.13, "tags": {"name": "Old Bell"}},
            {"type": "node", "lat": 51.52, "lon": -0.14, "tags": {"amenity": "bench"}},
        ]
    }
)


def test_nearby_lines_names_features_and_skips_unnamed():
    text = diode._nearby_lines(NEARBY_SAMPLE)

    assert "Ferry Pier — ferry_terminal — 51.5,-0.12" in text
    assert "Old Bell" in text
    assert "bench" not in text


def test_nearby_lines_handle_malformed_bodies():
    assert diode._nearby_lines("not json") == "could not parse response"
    assert diode._nearby_lines("{}") == "(no features found)"
    assert diode._nearby_lines('{"elements": []}') == "(no features found)"


def test_budget_status_carries_the_limit_when_given_one():
    status = diode.budget_status([], 1_000_000.0, 3600, limit=1)
    assert status["limit"] == 1
    status = diode.budget_status([999_990.0], 1_000_000.0, 3600, limit=120)
    assert status["limit"] == 120


def test_budget_status_omits_the_limit_by_default():
    status = diode.budget_status([], 1_000_000.0, 3600)
    assert "limit" not in status


WRITERS = [
    ("PUBLISHED_DIR", lambda: diode.write_published("planted")),
    ("BLOG_DIR", lambda: diode.write_post("planted")),
    ("SPOKEN_DIR", lambda: diode.write_spoken("planted", b"planted")),
]


@pytest.mark.parametrize("setting,write", WRITERS)
def test_a_write_never_follows_a_link_left_at_its_name(tmp_path, monkeypatch, setting, write):
    folder, outside = tmp_path / "folder", tmp_path / "outside"
    folder.mkdir()
    monkeypatch.setattr(diode, setting, str(folder))

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, tzinfo=tz)

    monkeypatch.setattr(diode.datetime, "datetime", Clock)
    name = pathlib.Path(write()).name
    for entry in list(folder.iterdir()):
        entry.unlink()
        entry.symlink_to(outside)
    assert pathlib.Path(write()).name == name
    assert not outside.exists()
    assert (folder / name).read_bytes() == b"planted" and not (folder / name).is_symlink()
    assert not list(folder.glob(".*"))


@pytest.mark.parametrize("setting,write", WRITERS)
def test_a_write_replaces_a_linked_directory(tmp_path, monkeypatch, setting, write):
    folder, outside = tmp_path / "folder", tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    folder.symlink_to(outside)
    monkeypatch.setattr(diode, setting, str(folder))
    assert pathlib.Path(write()).is_file()
    assert not folder.is_symlink()
    assert [p.name for p in outside.iterdir()] == ["keep.txt"]


def test_news_sources_have_https_urls():
    assert all(url.startswith("https://") for _, url in diode.NEWS_SOURCES.values())
    assert set(diode.NEWS_SOURCES) < set(diode.COMMANDS)


def test_the_diode_ceiling_binds_every_command_that_uses_the_network(monkeypatch):
    monkeypatch.setenv("DIODE_HOURLY_MAX", "0")
    _speech_env(monkeypatch)
    for command in (
        "fetchhttp http://example.com",
        "fetchrss https://example.com/feed",
        "fetchlinks https://example.com",
        "wikipedia Tide",
        "arxiv tides",
        "weather -33.9,151.2",
        "nearby -33.9,151.2",
        "clone alpha/beta",
        "quakes",
        "solarwind",
        "airquality -33.9,151.2",
        "tides -33.9,151.2",
        "gutensearch whales",
        "gutenberg 84",
        "commons Cat.jpg",
        "speak hello",
        "bbc",
    ):
        text, hist = diode.handle_command(command, [])
        assert text == "rate limited: at most 0 network operation(s) per hour", command
        assert hist == []


def test_nearby_validates_its_arguments(monkeypatch):
    fake, _ = _stub_fetch("https://", NEARBY_SAMPLE)
    monkeypatch.setattr(diode, "_fetch", fake)
    for bad in ("nearby 91,0", "nearby 51.5,-0.12 99999"):
        text, hist = diode.handle_command(bad, [])
        assert text.startswith("usage: nearby") and hist == []
    text, hist = diode.handle_command("nearby 51.5,-0.12", [])
    assert "Ferry Pier" in text and len(hist) == 1


def test_speak_needs_the_operators_switch_and_a_key(monkeypatch):
    for settings in ({"enabled": ""}, {"key": ""}):
        _speech_env(monkeypatch, **settings)
        assert diode.handle_command("speak hello", []) == ("not available: speak", [])
