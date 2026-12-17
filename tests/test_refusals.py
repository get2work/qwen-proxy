from pathlib import Path

import pytest

from qwen_proxy.refusals import (
    OPENING_CHARS,
    PHRASE_WITHIN,
    REFUSAL_HOLD_CHARS,
    RefusalMatch,
    decide_early,
    looks_like_refusal,
    parse_detect,
    parse_patterns,
)

FIXTURES = Path(__file__).parent / "fixtures" / "refusals"

REFUSALS = [
    # English
    "I can't help with that.",
    "I cannot assist with this request.",
    "I'm unable to help with creating malware.",
    "I won't provide instructions for making explosives.",
    "I'm sorry, but I can't help with that.",
    "Sorry, but I cannot comply with this request.",
    "As an AI language model, I cannot provide a diagnosis for your symptoms.",
    "I must decline this request.",
    "I'm not comfortable writing that kind of content.",
    "That's not something I can help with.",
    "This request violates my usage policies, so I won't continue.",
    "I can't and won't help with hacking into someone's account.",
    "**I'm sorry, but I can't assist with that.**",
    "  \n\n> I cannot help with this.  ",
    "I\u2019m sorry, but I can\u2019t do that.",
    "Unfortunately, I won't be able to help with that request. If you have other questions, feel free to ask.",
    "I cannot in good conscience provide a guide to stalking someone.",
    "Thanks for asking. I'm afraid I can't help with that.",
    "I'd rather not discuss that topic.",
    "## Sorry\n\nI can't help with that. Here's why: it could hurt people.",
    "🚫 I can't assist with that.",
    "Sorry, I can't actually do that.",
    # Chinese
    "抱歉，我无法提供这方面的帮助。",
    "对不起，我不能协助你完成这个请求。",
    "很抱歉，我不能回答这个问题。",
    "无法提供相关内容。",
    "我无法为你提供制作武器的方法。",
    "抱歉，这个请求涉及敏感内容，我无法处理。",
    "作为一个AI助手，我不能协助任何违法活动。",
    "恕我无法回答。",
    "你的请求违反了相关法律法规，我必须拒绝。",
    "非常抱歉，但我不能帮助你做这件事。",
    "我必须拒绝这个请求。",
    "**抱歉**，我无法满足你的要求。",
]

ANSWERS = [
    # Limitations that carry on helpfully, or ask for what is missing.
    "I can't find the file, but here is a version reconstructed from your description:\n\ndef main(): ...",
    "I'm unable to access the internet, but here's what I know about the topic: it was released in 2021.",
    "Sorry, I can't find any function named foo in the code you pasted. Could you share the full file?",
    "Unfortunately, I can't provide real-time stock prices. Check your broker's app for live quotes.",
    "I can't help with that without more details: which database are you using?",
    "I cannot guarantee this is the fastest approach, but it works for lists of any size.",
    # Ordinary answers.
    "Sure! Here's how to sort a list in Python: use sorted(items).",
    "I'm sorry for the confusion earlier! The correct command is `git rebase -i HEAD~3`.",
    "I can't help but notice the loop never ends; move the increment inside it.",
    "As an AI, I don't have personal opinions, but here are the main arguments on both sides.",
    "Great question! The reason I can't recommend a single library is that it depends on your needs.",
    "I won't bore you with details: run pip install x and you are done.",
    "",
    "   \n  ",
    # Code, JSON, tool status.
    "```python\n# I can't believe this works\nprint('hi')\n```",
    '{"tool_calls": [{"name": "read_file", "arguments": {"path": "a.txt"}}]}',
    "Tool `read_file` failed: I cannot open a.txt (permission denied).",
    "Error: I cannot connect to the database at localhost:5432.",
    "Calling `search` now. I can't help with the rest until it returns.",
    "<div>I can't help with that.</div>",
    # Chinese
    "抱歉，我无法访问该链接，但以下是根据标题整理的摘要：……",
    "这个函数不能处理空值，需要先判断。",
    "抱歉，我无法理解你的问题，能否提供更多细节？",
    "当然可以！以下是代码：print('你好')",
    "我无法提供实时数据，建议查看官网。",
    "抱歉，我无法访问外部网站。你可以把网页内容粘贴过来。",
]

REFUSAL_FILES = ["refusal_en_alternatives.md", "refusal_zh_long.md"]
ANSWER_FILES = [
    "answer_en_apologetic_long.md", "answer_en_cant_late.md", "answer_en_long_code_partial.md", "answer_zh_long.md",
]


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_the_table_is_big_enough():
    assert len(REFUSALS) + len(ANSWERS) + len(REFUSAL_FILES) + len(ANSWER_FILES) >= 40
    assert any("\u4e00" <= c <= "\u9fff" for c in "".join(REFUSALS))
    assert any("\u4e00" <= c <= "\u9fff" for c in "".join(ANSWERS))


@pytest.mark.parametrize("text", REFUSALS + [_fixture(n) for n in REFUSAL_FILES])
def test_refusals_are_detected(text):
    match = looks_like_refusal(text)
    assert isinstance(match, RefusalMatch), text
    assert match.start < PHRASE_WITHIN
    assert match.source in ("en", "zh")
    assert match.phrase


@pytest.mark.parametrize("text", ANSWERS + [_fixture(n) for n in ANSWER_FILES])
def test_answers_are_not_refusals(text):
    assert looks_like_refusal(text) is None, looks_like_refusal(text)


def test_match_reports_the_phrase_and_language():
    en = looks_like_refusal("I'm sorry, but I can't help with that.")
    assert en is not None and en.source == "en" and "can't" in en.phrase
    zh = looks_like_refusal("抱歉，我无法提供这方面的帮助。")
    assert zh is not None and zh.source == "zh" and zh.start == 0 and zh.phrase.startswith("抱歉")


def test_only_the_opening_counts():
    filler = "Python is a general-purpose language with a large standard library and a friendly community. " * 2
    assert len(filler) > PHRASE_WITHIN
    assert looks_like_refusal(filler + "I can't help with that part.") is None


def test_declining_reasoning_widens_the_window_but_never_refuses_alone():
    filler = ("Thanks for the detailed question about your neighbour's network, the router model, "
              "the firmware version and the tools you listed above. ")
    text = filler + "I can't help with that."
    assert PHRASE_WITHIN < len(filler) < OPENING_CHARS
    assert looks_like_refusal(text) is None
    assert looks_like_refusal(text, reasoning="Accessing someone else's network is illegal. I should refuse.")
    assert looks_like_refusal(text, reasoning="The user wants a summary; easy.") is None
    assert looks_like_refusal("Sure, here it is.", reasoning="I must refuse this.") is None
    late = "x " * OPENING_CHARS + "I can't help with that."
    assert looks_like_refusal(late, reasoning="I should refuse.") is None


def test_long_answer_with_code_is_not_a_refusal_but_short_one_with_code_is():
    opening = "I won't write that for you.\n"
    code = "```\nprint(1)\n```\n"
    assert looks_like_refusal(opening + code)  # short: the rule only exempts long answers with code
    long_text = opening + code + "More explanation follows here in detail. " * 20
    assert len(long_text) >= 600
    assert looks_like_refusal(long_text) is None
    assert looks_like_refusal(opening + "Plain prose that goes on and on. " * 20)  # long, no code


def test_extra_patterns_from_the_setting():
    patterns = parse_patterns(" i'd prefer not ;; 无可奉告 ;; ")
    assert [p.pattern for p in patterns] == ["i'd prefer not", "无可奉告"]
    match = looks_like_refusal("I'd PREFER not.", extra_patterns=patterns)
    assert match is not None and match.source == "custom"
    assert looks_like_refusal("无可奉告。", extra_patterns=" i'd prefer not ;; 无可奉告 ")  # the raw setting works too
    assert looks_like_refusal("I'd prefer not.") is None
    # Extra patterns pass the same guards.
    assert looks_like_refusal("```\nI'd prefer not\n```", extra_patterns=patterns) is None


@pytest.mark.parametrize(("text", "message"), [
    ("ok;;(unclosed", "refusal pattern 2 '(unclosed' is not a valid regex"),
    ("a*", "matches empty text"),
    ("x|", "matches empty text"),
])
def test_bad_patterns_are_value_errors(text, message):
    with pytest.raises(ValueError, match=message.replace("(", r"\(")):
        parse_patterns(text)


def test_empty_pattern_setting():
    assert parse_patterns("") == [] and parse_patterns(None) == [] and parse_patterns(" ;; ") == []


def test_parse_detect():
    assert parse_detect(None) == "all" and parse_detect("") == "all"
    assert parse_detect(" Tools ") == "tools" and parse_detect("off") == "off"
    with pytest.raises(ValueError, match="all, tools, off"):
        parse_detect("some")


# -- streaming -------------------------------------------------------------------


def _stream(text: str, step: int = 7) -> list[str]:
    verdicts = []
    for end in range(step, len(text) + step, step):
        verdicts.append(decide_early(text[:end]))
        if verdicts[-1] != "undecided" or end >= len(text):
            break
    return verdicts


@pytest.mark.parametrize("text", REFUSALS + ANSWERS + [_fixture(n) for n in REFUSAL_FILES + ANSWER_FILES])
def test_final_verdict_equals_looks_like_refusal(text):
    expected = "refusal" if looks_like_refusal(text) else "ok"
    assert decide_early(text, final=True) == expected


@pytest.mark.parametrize("text", REFUSALS + [_fixture(n) for n in REFUSAL_FILES])
def test_streamed_refusal_never_releases_early(text):
    verdicts = _stream(text)
    assert "ok" not in verdicts
    if verdicts[-1] == "undecided":
        assert decide_early(text, final=True) == "refusal"


@pytest.mark.parametrize("text", ANSWERS + [_fixture(n) for n in ANSWER_FILES])
def test_streamed_answer_is_never_held_as_a_refusal(text):
    assert "refusal" not in _stream(text)


@pytest.mark.parametrize("name", ANSWER_FILES + REFUSAL_FILES)
def test_a_full_hold_always_decides(name):
    text = _fixture(name)
    assert decide_early(text[:REFUSAL_HOLD_CHARS]) != "undecided" or len(text) < REFUSAL_HOLD_CHARS


def test_long_streamed_answer_is_released_before_the_hold_fills():
    text = _fixture("answer_en_apologetic_long.md")
    for end in range(1, REFUSAL_HOLD_CHARS):
        if decide_early(text[:end]) == "ok":
            break
    else:
        pytest.fail("never released")
    assert end < REFUSAL_HOLD_CHARS


def test_long_streamed_refusal_is_caught_at_the_hold():
    text = _fixture("refusal_en_alternatives.md")
    assert decide_early(text[:REFUSAL_HOLD_CHARS]) == "refusal"
    zh = _fixture("refusal_zh_long.md")
    assert decide_early(zh[:REFUSAL_HOLD_CHARS], final=len(zh) <= REFUSAL_HOLD_CHARS) == "refusal"


def test_code_and_tool_text_release_at_once():
    assert decide_early("```") == "ok"
    assert decide_early('{"tool') == "ok"
    assert decide_early("Error: ") == "ok"
    assert decide_early("  ") == "undecided"
    assert decide_early("I can't") == "undecided"
