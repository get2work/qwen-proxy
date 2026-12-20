"""Raw <keep> wrappers in the answer, not in other parts of a turn."""

import json

import pytest

from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ContentEvent, DoneEvent
from qwen_proxy.keep import KeepFilter
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.tools import PROSE_LIMIT
from test_direct_object_response import unpack
from test_integration_chat import LOOKUP, FakeQwen, frames, fresh_state, qwen_sse, serve  # noqa: F401

CHAT = "/v1/chat/completions"
USER = {"role": "user", "content": "<keep>Question</keep>"}
CODE = "```xml\n<keep>Example</keep>\n```"


def filtered(parts):
    keep = KeepFilter()
    return "".join(keep.feed(p) for p in parts) + keep.finish()


@pytest.mark.parametrize(("raw", "visible"), [
    ("<keep>The answer (...).</keep>", "The answer (...)."),
    ("Intro\r\n  <keep>你好  \r\n\tworld</keep> \n<keep>Next.</keep>\n", "Intro\r\n  你好  \r\n\tworld \nNext.\n"),
    ("<keep>Try `</keep>` and \\</keep>.\n" + CODE + "\nDone.</keep>", "Try `</keep>` and \\</keep>.\n" + CODE + "\nDone."),
    ("~~~~\n<keep>x</keep>\n~~~\n<keep>y</keep>\n~~~~\n<keep>Z</keep>",
     "~~~~\n<keep>x</keep>\n~~~\n<keep>y</keep>\n~~~~\nZ"),
    ("<keep>Use <keep>this</keep> to mark it.</keep>", "Use <keep>this</keep> to mark it."),
    ("<keep>The <keep> tag is used here.</keep>", "The <keep> tag is used here."),
    ("<keep>The opening tag (<keep>) marks text.</keep>", "The opening tag (<keep>) marks text."),
    ("<keep>Use (<keep>this</keep>) here.</keep>", "Use (<keep>this</keep>) here."),
    ("<keep>The closing tag (</keep>) ends it.</keep>", "The closing tag (</keep>) ends it."),
    ("<keep>The </keep> tag ends it.</keep>", "The </keep> tag ends it."),
    ("<keep>Use <keep> and </keep> as tags.</keep>", "Use <keep> and </keep> as tags."),
    ('<keep>Write "<keep>".</keep>', 'Write "<keep>".'),
    ('<keep>Use "</keep>" to close.</keep>', 'Use "</keep>" to close.'),
    ("<keep>Spaced\n  </keep> \n", "Spaced\n   \n"),
    ("<keep>Use <keep>text </keep>", "Use <keep>text </keep>"),
    ("<keep>First</keep><keep>Next</keep>", "FirstNext"),
    ("<keep>First</keep> <keep>Next</keep>", "First Next"),
    ("<keep>First </keep> <keep>Next</keep>", "First  Next"),
    ("<keep>First </keep>  <keep>Next</keep>", "First   Next"),
    ("<keep>First\t</keep> \t  <keep>Next</keep>", "First\t \t  Next"),
    ("<keep>First </keep>  \r\n<keep>Next</keep>", "First   \r\nNext"),
    ("<keep>First </keep>  <kee", "First </keep>  <kee"),
    ("<keep>Mention </keep>  <keep> as tags.</keep>", "Mention </keep>  <keep> as tags."),
    ("<keep>The </keep>  tag ends it.</keep>", "The </keep>  tag ends it."),
    ("<keep>Mention </keep> <keep> as tags.</keep>", "Mention </keep> <keep> as tags."),
    ("<keep>Here:\n\n    print(42)</keep>", "Here:\n\n    print(42)"),
    ("<keep>Here:\n\n    print(42)</keep>\n", "Here:\n\n    print(42)\n"),
    ("<keep>Here:\r\n\r\n    print(42)</keep>\r\n", "Here:\r\n\r\n    print(42)\r\n"),
    ("<keep>Here:\n\n\tprint(42)</keep> \t\r\n\n", "Here:\n\n\tprint(42) \t\r\n\n"),
    ("<keep>Here:\n\n    <keep>literal</keep>\r\n    more</keep>\r\n",
     "Here:\n\n    <keep>literal</keep>\r\n    more\r\n"),
    ("<keep>Here:\n\n    print(42)\n</keep>", "Here:\n\n    print(42)\n"),
    ("<keep>Here:\n```py\nx=1\n```</keep>", "Here:\n```py\nx=1\n```"),
    ("<keep>~~~xml\r\n<keep>literal</keep>\r\n~~~~ \t</keep><keep>Next</keep>",
     "~~~xml\r\n<keep>literal</keep>\r\n~~~~ \tNext"),
    ("```md\n``` xml\n<keep>example</keep>\n``` \t\n<keep>OK</keep>",
     "```md\n``` xml\n<keep>example</keep>\n``` \t\nOK"),
    ("<keep>Example:\n\n    </keep>\n\t`<keep>\n\nDone.</keep>", "Example:\n\n    </keep>\n\t`<keep>\n\nDone."),
    ("    ```\n\n   <keep>OK</keep>", "    ```\n\n   OK"),
    ("<keep>More</keep>\n<kee", "More\n<kee"),
    ("<keep>More</kee", "More</kee"),
])
def test_every_split(raw, visible):
    assert filtered(raw) == visible  # one character per delta
    for i in range(len(raw) + 1):
        assert filtered([raw[:i], "", raw[i:]]) == visible


@pytest.mark.parametrize("text", [
    "Use <keep>this</keep> or <keep> and </keep>.", "<keep> and </keep> are tags.",
    "`<keep>abc</keep>` and `` `<keep>` ``", "\\<keep>demo\\</keep>",
    "Here:\n\n    print(42)</keep>", "Example:\n\n    <keep>literal</keep>",
    "Example:\n\n    <keep>literal</keep>\n", "\t<keep>literal</keep>", "  \t<keep>literal</keep>",
    "~~~\n~~~ \txml\n<keep>literal</keep>\n~~~", "```\n    ```\n<keep>literal</keep>\n```",
    CODE, "```\n<keep>unfinished code</keep>", "<keeper>ok</keeper>\n<keep attr='x'>x</keep>",
    "```md\n```xml\n<keep>nested example</keep>\n```", "<keep>, </keep> are examples.",
    "</keep>\n<KEEP>abc</KEEP>\n<other>abc</other>\n<keep>", "<", "<ke", "<keep",
])
def test_literals(text):
    assert filtered(text) == filtered([text]) == text


@pytest.mark.parametrize("prefix", ["First ", "Here:\n\n    print(42)"])
def test_ambiguous_close_has_bounded_whitespace_lookahead(prefix):
    keep = KeepFilter()
    assert keep.feed("<keep>" + prefix + "</keep>" + " " * 64) == prefix
    assert keep.feed(" ") == "</keep>" + " " * 65
    assert keep.finish() == ""


def test_plain_text_streams_without_losing_context():
    keep = KeepFilter()
    prose = "Just ordinary prose." * 50000
    assert keep.feed("<keep>" + prose) == prose
    assert keep.feed("</keep><keep>" + prose + "</kee") == prose
    assert keep.feed("p>\n```\n" + prose) == "\n```\n" + prose
    assert keep.feed("\n<keep>literal</keep>\n```\n") == "\n<keep>literal</keep>\n```\n"
    assert keep.feed(prose) == prose
    assert keep.feed("<keep>literal</keep>") == "<keep>literal</keep>"
    assert keep.finish() == ""


def test_only_a_possible_marker_waits():
    keep = KeepFilter()
    assert keep.feed("Plain prose <") == "Plain prose <"
    assert keep.feed(" 3.\n<kee") == " 3.\n"
    assert keep.feed("p>The") == "The"
    assert keep.feed(" answer.</k") == " answer."
    assert keep.feed("eep>\n<ke") == "\n"
    assert keep.finish() == "<ke"
    assert keep.finish() == ""


@pytest.mark.parametrize("stream", [False, True])
def test_wrapped_examples_in_chat(stream):
    example = "Example:\n\n    <keep>literal</keep>\n\n```md\n``` xml\n<keep>literal</keep>\n```"
    raw = "<keep>The <keep> tag.</keep><keep>" + example + "</keep>"
    with serve(FakeQwen(qwen_sse(*raw))) as http:
        reply = http.post(CHAT, json={"messages": [USER], "stream": stream})
        assert unpack(reply, stream) == ("The <keep> tag." + example, [], "stop")


@pytest.mark.parametrize("stream", [False, True])
def test_split_wrapper_whitespace_in_chat(stream):
    parts = ["<keep>First </kee", "p> ", " <ke", "ep>Here:\n\n    print(42)</keep>", "\r", "\n"]
    with serve(FakeQwen(qwen_sse(*parts))) as http:
        reply = http.post(CHAT, json={"messages": [USER], "stream": stream})
        assert unpack(reply, stream) == ("First   Here:\n\n    print(42)\r\n", [], "stop")


@pytest.mark.parametrize("stream", [False, True])
def test_visible_reply_is_the_cache_key(stream):
    think = "<keep>Thinking</keep>"
    raw = "<keep>The answer (...).</keep>\n\n" + CODE + "\n<kee"
    visible = "The answer (...).\n\n" + CODE + "\n<kee"
    qwen = FakeQwen(qwen_sse(*raw, think=think), qwen_sse("<keep>Again.</keep>", rid="r2"))
    with serve(qwen) as http:
        first = http.post(CHAT, json={"messages": [USER], "stream": stream})
        assert unpack(first, stream) == (visible, [], "stop")
        if stream:
            out = frames(first.text)
            assert any(c.get("usage", {}).get("total_tokens") == 7 for c in out[:-1])
            assert {"reasoning_content": think} in [c["choices"][0]["delta"] for c in out[:-1] if c.get("choices")]
        else:
            assert first.json()["choices"][0]["message"]["reasoning_content"] == think
        history = [USER, {"role": "assistant", "content": visible}, {"role": "user", "content": "Again?"}]
        second = http.post(CHAT, json={"messages": history, "stream": stream})
        assert unpack(second, stream) == ("Again.", [], "stop")
    assert USER["content"] in qwen.prompts()[0]
    assert len(qwen.called("create_chat")) == 1
    assert qwen.called("stream")[1]["payload"]["parent_id"] == "resp-1"


@pytest.mark.parametrize("stream", [False, True])
def test_only_the_text_left_after_tool_parsing(stream):
    args = {"q": "<keep>literal</keep>\n" + CODE}
    call = json.dumps({"tool_calls": [{"name": "lookup", "arguments": args}]})
    # Just over the parser's example limit. Removing the tags first would turn this into a call.
    example = call + "\n<keep>" + "x" * PROSE_LIMIT + "</keep>"
    qwen = FakeQwen(qwen_sse("<keep>Checking.</keep>\n", call), qwen_sse(example))
    with serve(qwen) as http:
        body = {"messages": [USER], "stream": stream, "tools": [LOOKUP]}
        text, calls, finish = unpack(http.post(CHAT, json=body), stream)
        assert (text, finish) == ("Checking.", "tool_calls")
        [lookup] = calls
        assert json.loads(lookup["function"]["arguments"]) == args
        assert unpack(http.post(CHAT, json=body), stream) == (call + "\n" + "x" * PROSE_LIMIT, [], "stop")


@pytest.mark.parametrize("options", [
    {"followup": True, "conversation_id": "chat-0001"},  # rollover summary, no history
    {"fallback": False},  # TTS
    {"chat_type": "t2i"},
])
async def test_not_a_visible_text_turn(options):
    raw = "<keep>Unchanged.</keep>"
    client = QwenClient(FakeQwen(qwen_sse(*raw)))
    try:
        turn = ChatRequest(model="qwen4-max", messages=[USER], **options)
        events = [e async for e in client.create_chat(turn)]
        assert "".join(e.text for e in events if isinstance(e, ContentEvent)) == raw
        assert isinstance(events[-1], DoneEvent)
    finally:
        await client.close()


def test_flush_before_in_band_error():
    set_settings(Settings(refusal_detect="off"))
    reply = qwen_sse("<keep>Partial</kee").replace("[DONE]", '{"error":{"code":"unauthorized"}}')
    qwen = FakeQwen(reply)
    with serve(qwen) as http:
        response = http.post(CHAT, json={"messages": [USER], "stream": True, "conversation_id": "chat-0001"})
    out = frames(response.text)
    assert out[-1] == "[DONE]" and "error" in out[-2]
    assert "".join(c["choices"][0]["delta"].get("content", "") for c in out[:-2] if c.get("choices")) == "Partial</kee"
    assert len(qwen.called("stream")) == 1
