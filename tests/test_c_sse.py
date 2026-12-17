"""Lane C: SSE framing, in-band errors, the v2 chunk decoder (A/B, summaries, index 0), redaction, dumps."""

from __future__ import annotations

import json
import logging

import pytest

from qwen_proxy.contracts import ContentEvent, MediaDoneEvent, MediaEvent, ReasoningEvent
from qwen_proxy.errors import AuthError, ModelUnavailable, QwenError, RateLimited, UpstreamRejected
from qwen_proxy.sse import (
    ChunkDecoder,
    SseDump,
    iter_sse_data,
    iter_sse_json,
    raise_for_answer,
    raise_for_chunk,
    redact,
)


async def _chunks(*parts: str):
    for part in parts:
        yield part


async def _data(*parts: str) -> list[str]:
    return [d async for d in iter_sse_data(_chunks(*parts))]


# -- framing ---------------------------------------------------------------


async def test_events_split_across_chunks_are_joined():
    assert await _data('data: {"a"', ': 1}\n', '\ndata: {"b": 2}\n\n') == ['{"a": 1}', '{"b": 2}']


async def test_multiline_data_is_joined_with_newline():
    assert await _data("data: one\ndata: two\n\n") == ["one\ntwo"]


async def test_crlf_and_bare_cr_are_tolerated():
    assert await _data("data: x\r\n\r\ndata: y\r\rdata: z\n\n") == ["x", "y", "z"]


async def test_done_ends_the_stream():
    assert await _data("data: a\n\ndata: [DONE]\n\ndata: b\n\n") == ["a"]


async def test_comments_and_other_fields_are_ignored():
    assert await _data(": keep-alive\n\nevent: x\nid: 3\n\ndata:no-space\n\n") == ["no-space"]


async def test_last_event_without_blank_line_is_flushed():
    assert await _data("data: tail") == ["tail"]


async def test_non_sse_json_body_is_one_chunk():
    body = '{"success": false, "data": {"code": "Bad_Request", "details": "nope"}}'
    assert [c async for c in iter_sse_json(_chunks(body))] == [json.loads(body)]


async def test_invalid_json_and_non_objects_are_skipped():
    chunks = [c async for c in iter_sse_json(_chunks("data: {bad\n\ndata: [1]\n\ndata: {\"ok\": 1}\n\n"))]
    assert chunks == [{"ok": 1}]


# -- in-band errors -------------------------------------------------------


def test_error_chunk_raises_rejection():
    with pytest.raises(UpstreamRejected, match="Qwen rejected the request: Bad_Request: broken"):
        raise_for_chunk({"error": {"code": "Bad_Request", "details": "broken"}})


def test_success_false_raises_with_message():
    with pytest.raises(UpstreamRejected, match="limit"):
        raise_for_chunk({"success": False, "data": {"code": "X", "message": "limit"}})


def test_not_found_model_is_model_unavailable():
    with pytest.raises(ModelUnavailable):
        raise_for_chunk({"success": False, "data": {"code": "Not_Found", "details": "Model not found"}})


def test_not_found_without_model_is_a_plain_rejection():
    with pytest.raises(UpstreamRejected):
        raise_for_chunk({"error": {"code": "Not_Found", "details": "chat gone"}})


def test_unauthorized_code_is_auth_error():
    with pytest.raises(AuthError):
        raise_for_chunk({"success": False, "data": {"code": "unauthorized"}})


def test_ordinary_chunk_does_not_raise():
    raise_for_chunk({"choices": [{"delta": {"content": "hi"}}], "success": True})


@pytest.mark.parametrize("answer, exc", [
    ({"success": False, "status": 401, "raw": ""}, AuthError),
    ({"success": False, "status": 429, "raw": ""}, RateLimited),
    ({"success": False, "status": 400, "raw": "bad"}, UpstreamRejected),
    ({"success": False, "status": 502, "raw": "gw"}, QwenError),
    ({"success": False, "data": {"code": "Not_Found", "details": "model x"}}, ModelUnavailable),
])
def test_raise_for_answer(answer, exc):
    with pytest.raises(exc):
        raise_for_answer(answer, "doing it")


def test_raise_for_answer_accepts_success():
    raise_for_answer({"success": True, "data": {"id": "c"}}, "x")


# -- decoder ---------------------------------------------------------------


def chunk(content=None, *, phase=None, rid=None, index=0, **delta):
    if content is not None:
        delta["content"] = content
    if phase is not None:
        delta["phase"] = phase
    out = {"choices": [{"index": index, "delta": delta}]}
    if rid:
        out["response_id"] = rid
    return out


def created(rid, index):
    return {"response.created": {"response_id": rid, "response_index": index}}


def summary(*paragraphs, rid=None):
    return chunk(phase="thinking_summary", rid=rid, extra={"summary_thought": {"content": list(paragraphs)}})


def feed_all(decoder, *chunks):
    events = []
    for c in chunks:
        events.extend(decoder.feed(c))
    return events


def texts(events, kind=ContentEvent):
    return "".join(e.text for e in events if isinstance(e, kind))


def test_answer_and_plain_content_are_content():
    events = feed_all(ChunkDecoder(), chunk("a", phase="answer"), chunk("b"))
    assert events == [ContentEvent("a"), ContentEvent("b")]


def test_think_phase_and_reasoning_field_are_reasoning():
    events = feed_all(ChunkDecoder(), chunk("t", phase="think"), chunk(reasoning="r"))
    assert events == [ReasoningEvent("t"), ReasoningEvent("r")]


def test_only_choice_index_zero_is_read():
    c = {"choices": [{"index": 1, "delta": {"content": "B"}}, {"index": 0, "delta": {"content": "A"}}]}
    assert ChunkDecoder().feed(c) == [ContentEvent("A")]
    assert ChunkDecoder().feed({"choices": [{"index": 1, "delta": {"content": "B"}}]}) == []


def test_usage_is_recorded_not_emitted():
    decoder = ChunkDecoder()
    assert decoder.feed({"usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7}}) == []
    assert decoder.usage == {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7}


def test_image_phases():
    decoder = ChunkDecoder()
    events = feed_all(decoder, chunk("https://img/1.png", phase="image_gen", status="typing"),
                      chunk("", phase="image_gen", status="finished"))
    assert events == [MediaEvent("https://img/1.png", "image"), MediaDoneEvent("image")]


def test_video_kind_comes_from_the_decoder():
    events = ChunkDecoder(media_kind="video").feed(chunk("https://v/1.mp4", phase="image_gen", status="typing"))
    assert events == [MediaEvent("https://v/1.mp4", "video")]


def test_cumulative_summary_emits_only_growth():
    decoder = ChunkDecoder()
    events = feed_all(decoder, summary("Plan"), summary("Plan the"), summary("Plan the work"),
                      summary("Plan the work", "Second"))
    assert texts(events, ReasoningEvent) == "Plan the work\n\nSecond"


def test_summary_paragraph_ending_in_newline_gets_no_extra_separator():
    events = feed_all(ChunkDecoder(), summary("One\n"), summary("One\n", "Two"))
    assert texts(events, ReasoningEvent) == "One\nTwo"


def test_rewritten_summary_paragraph_is_not_resent():
    events = feed_all(ChunkDecoder(), summary("Alpha", "Beta"), summary("Alpha", "Gamma"),
                      summary("Alpha", "Gamma!"))
    assert texts(events, ReasoningEvent) == "Alpha\n\nBeta!"


def test_summary_restart_emits_separator_and_starts_over():
    decoder = ChunkDecoder()
    events = feed_all(decoder, summary("First", "Second"), summary("New"), summary("New", "More"))
    assert texts(events, ReasoningEvent) == "First\n\nSecond\n\nNew\n\nMore"


def test_summary_restart_when_first_paragraph_changes():
    events = feed_all(ChunkDecoder(), summary("Old"), summary("Different"))
    assert texts(events, ReasoningEvent) == "Old\n\nDifferent"


def test_summary_title_is_deduplicated():
    title = chunk(phase="thinking_summary", extra={"summary_title": {"content": ["Thinking"]}})
    events = feed_all(ChunkDecoder(), title, title)
    assert events == [ReasoningEvent("Thinking", title=True)]


def test_locks_onto_the_first_response_id_and_drops_foreign(caplog):
    decoder = ChunkDecoder()
    with caplog.at_level(logging.WARNING):
        events = feed_all(decoder, chunk("a", rid="r1"), chunk("X", rid="r2"), chunk("b", rid="r1"),
                          chunk("Y", rid="r2"))
    assert texts(events) == "ab"
    assert decoder.response_id == "r1" and decoder.reusable
    assert sum("foreign" in r.message for r in caplog.records) == 1


def test_ab_primary_first_alternative_dropped():
    decoder = ChunkDecoder()
    events = feed_all(decoder, created("p", "0"), chunk("P1", rid="p"), created("alt", "1"),
                      chunk("A1", rid="alt"), chunk("P2", rid="p"))
    assert texts(events) == "P1P2"
    assert decoder.response_id == "p" and decoder.reusable


def test_ab_alternative_streamed_first_switches_and_replays_primary():
    decoder = ChunkDecoder()
    events = feed_all(
        decoder,
        created("alt", "1"),           # nothing emitted yet
        chunk("P1", rid="p"),          # held: p is not known yet
        created("p", "0"),
        chunk("P2", rid="p"),
        chunk("A1", rid="alt"),
    )
    assert texts(events) == "P1P2"
    assert decoder.response_id == "p" and decoder.reusable


def test_ab_alternative_already_emitted_is_kept(caplog):
    decoder = ChunkDecoder()
    with caplog.at_level(logging.WARNING):
        events = feed_all(decoder, chunk("A1", rid="alt"), created("alt", "1"), created("p", "0"),
                          chunk("P1", rid="p"), chunk("A2", rid="alt"))
    assert texts(events) == "A1A2"
    assert decoder.response_id == "alt" and not decoder.reusable
    assert any("kept it" in r.message for r in caplog.records)


def test_only_alternative_announced_is_used_but_not_reusable(caplog):
    decoder = ChunkDecoder()
    with caplog.at_level(logging.WARNING):
        events = feed_all(decoder, created("alt", "1"), chunk("A", rid="alt"))
    assert texts(events) == "A"
    assert decoder.response_id == "alt" and not decoder.reusable
    assert any("only alternative" in r.message for r in caplog.records)


def test_switch_resets_summary_state():
    decoder = ChunkDecoder()
    events = feed_all(decoder, created("alt", "1"), summary("x", rid="p"), created("p", "0"),
                      summary("x", "y", rid="p"))
    assert texts(events, ReasoningEvent) == "x\n\ny"


def test_events_counter_counts_emitted_events():
    decoder = ChunkDecoder()
    feed_all(decoder, chunk("a"), {"usage": {"output_tokens": 1}}, chunk("b"))
    assert decoder.events == 2


def test_feed_raises_in_band_errors():
    with pytest.raises(UpstreamRejected):
        ChunkDecoder().feed({"error": {"code": "Bad_Request", "details": "x"}})


# -- redaction and dumps --------------------------------------------------

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJpZCI6IjEifQ.c2lnbmF0dXJl"


@pytest.mark.parametrize("text, secret", [
    ("Authorization: Bearer abc.def-123", "abc.def-123"),
    ("Cookie: token=secret1; ssxmod_itna=zzz", "secret1"),
    ('{"access_token": "tok-1", "refresh_token": "ref-2"}', "tok-1"),
    ('{"access_token": "tok-1", "refresh_token": "ref-2"}', "ref-2"),
    (f"data: {{\"x\": \"{JWT}\"}}", JWT),
    ("set refresh_token=rt-9; path=/", "rt-9"),
])
def test_redact_hides_secrets(text, secret):
    assert secret not in redact(text)


def test_redact_keeps_ordinary_text():
    text = 'data: {"choices":[{"delta":{"content":"hello"}}],"usage":{"input_tokens":3}}'
    assert redact(text) == text


def test_sse_dump_writes_redacted_file(tmp_path):
    dump = SseDump(tmp_path / "dumps")
    dump.write("data: {\"token\": \"t-1\"}\n\n")
    dump.write("data: [DONE]\n\n")
    dump.close()
    files = list((tmp_path / "dumps").glob("sse-*-*.txt"))
    assert len(files) == 1 and files[0].name.count("-") >= 3
    body = files[0].read_text(encoding="utf-8")
    assert "t-1" not in body and "[DONE]" in body


def test_sse_dump_without_writes_creates_nothing(tmp_path):
    SseDump(tmp_path / "d").close()
    assert not (tmp_path / "d").exists()
