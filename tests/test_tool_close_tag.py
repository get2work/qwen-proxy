"""Synthetic web replies: the visible residue need not be the original batch."""

import json

import pytest

from qwen_proxy import tools
from qwen_proxy.tools import split_tool_calls
from test_tool_envelopes import USE_TOOL

PROSE = "I'll inspect the image:"
HEAD = '{"tool_calls": ['
PATH = (r"C:\Users\test\AppData\Roaming\Enma\attachments\3ed637d5-0000-0000-0000-000000000000"
        r"\a1fdf4ff.png")
RAW = PATH.replace("test", "Demo")
IMAGE = {"name": "analyze_image", "arguments": {"path": PATH, "question": "Describe the dots."}}
WRAPPED = {"name": "UseTool", "arguments": IMAGE}
SHORT = json.dumps(WRAPPED)[:-1]
X, Y, Z = ['{"name":"lookup","arguments":{"q":"' + q + '"}}' for q in "xyz"]
LOOKUP = {"name": "lookup", "parameters": {"type": "object", "properties": {"q": {"type": "string"}},
                                            "required": ["q"]}}
ANALYZE = {"name": "analyze_image", "parameters": {
    "type": "object", "required": ["path", "question"],
    "properties": {"path": {"type": "string"}, "question": {"type": "string"}},
}}
TOOLS = [LOOKUP, ANALYZE]


def batch(*items, end="] </tool>"):
    return HEAD + ", ".join(items) + end


def literal(path):
    return SHORT.replace(json.dumps(PATH), '"' + path + '"')


def check(text, expected, content="", tools=TOOLS):
    calls, left = split_tool_calls(text, tools)
    assert [{"name": c.name, "arguments": c.arguments} for c in calls] == expected
    assert left == content
    assert len({c.id for c in calls}) == len(expected)


def stays(text, tools=TOOLS):
    assert split_tool_calls(text, tools) == ([], text)


@pytest.mark.parametrize("end", [", , ] </tool>", ", ]</tool>", "] </tool>", "]}</tool>\r\n"])
@pytest.mark.parametrize("opener", ["", "<tool>", "<tool>\r\n"])
def test_short_wrapper_with_json_escaped_path(end, opener, caplog):
    text = PROSE + "\n" + opener + batch(SHORT, end=end)
    check(text, [IMAGE], PROSE)
    check(text, [WRAPPED], PROSE, [USE_TOOL])
    check(text, [WRAPPED], PROSE, [*TOOLS, USE_TOOL])
    assert not caplog.records


@pytest.mark.parametrize("slot", range(3))
@pytest.mark.parametrize("item", [SHORT, json.dumps(WRAPPED), literal(RAW)], ids=["short", "closed", "raw"])
def test_siblings_survive_once_in_order(slot, item):
    items, expected = [X, Y], [json.loads(X), json.loads(Y)]
    items.insert(slot, item)
    args = {**IMAGE["arguments"], "path": RAW if item == literal(RAW) else PATH}
    expected.insert(slot, {"name": "analyze_image", "arguments": args})
    check(PROSE + "\n" + batch(*items), expected, PROSE)
    expected[slot] = {"name": "UseTool", "arguments": expected[slot]}
    check(batch(*items), expected, tools=[LOOKUP, USE_TOOL])


@pytest.mark.parametrize("prefix", ["", "Checking:\n", "Let me look up both entries.\n\n<tool>"])
def test_three_complete_calls_not_the_rendered_residue(prefix):
    check(prefix + batch(X, Y, Z, end="]</tool>"), list(map(json.loads, (X, Y, Z))),
          prefix.removesuffix("<tool>").strip())
    stays(prefix + '{"tool_calls": </tool>')


def test_only_the_direct_path_is_repaired():
    question = 'literal ] </tool>, "path": "C:\\Users\\Demo",\n<function=lookup></function>'
    item = json.dumps({"name": "analyze_image", "arguments": {"question": question, "path": RAW}})
    check(batch(item.replace(json.dumps(RAW), '"' + RAW + '"')), [json.loads(item)])
    stays(batch(item.replace(json.dumps(question), '"' + RAW + '"'), X))
    stays(batch(X.replace('"x"', '"' + RAW + '"'), Y))
    stays(batch(literal(RAW).replace('"path":', '"path":"a","path":'), Y))
    stays(batch(literal(RAW).replace('"path":', '"nested":{"path":').replace(', "question"', '}, "question"'), Y),
          [LOOKUP, USE_TOOL])
    stays(batch(literal(RAW).replace('"question": "Describe the dots."', '"question":false'), Y),
          [*TOOLS, USE_TOOL])


@pytest.mark.parametrize("path", [PATH, r"C:\Users\Demo\file.png", r"C:\Users\new", r"C:\Users\u0041",
                                  r"C:\Users\\Demo", r"C:\\Users\Demo", r"C:\temp\new", r"\Users\Demo",
                                  r"C:Users\Demo", r"C:\Users\Demo/other", r"C:\Users\*", "C:\\Users\\"])
def test_never_guess_ambiguous_or_non_drive_paths(path):
    stays(batch(X, literal(path), Y), [*TOOLS, USE_TOOL])
    stays(batch(literal(path), end=", , ] </tool>"))


@pytest.mark.parametrize("bad", [
    X, "null", "{}", X[:-1], SHORT[:-1], SHORT + "}}", SHORT.replace("UseTool", "data"),
    X.replace("lookup", "unknown"), X.replace('"x"', '"x","q":"z"'), X.replace('"x"', "true"),
    X.replace('"x"', '"x",'), X.replace('"x"', r'"\ud800"'), X.replace('"x"', "NaN"),
    X.replace('"q":"x"', ''), X.replace('"q"', '"other"'), X.replace('"q":', '"q":"x","extra":'),
    '{"name":"lookup"}', '{"name":"lookup","q":"x"}', '{"name":"lookup","arguments":' + Y + '}',
    '{"name":"UseTool","arguments":{"name":"lookup"}}', SHORT.replace('"question": ', '"other": '),
    SHORT.replace('"path":', '"path":null,"path":'), SHORT.replace('"path":', '"name":"lookup","path":'),
])
def test_bad_item_rejects_every_sibling(bad):
    for items in ((X, bad, Y), (bad, X), (X, bad)):
        stays(batch(*items))


def test_only_trailing_slots_and_no_ambiguous_missing_nested_brace():
    stays(batch(X, "", Y))
    stays(batch("", Y))
    stays(batch(X + Y))
    data = {"name": "UseTool", "arguments": {"name": "store", "arguments": {"data": json.loads(Y)}}}
    check(batch(json.dumps(data)), [data], tools=[USE_TOOL, LOOKUP])
    stays(batch(json.dumps(data)[:-1], X), [USE_TOOL, LOOKUP])


def test_no_fallback_from_a_bad_offer_or_an_invalid_declared_wrapper():
    text = batch(X, SHORT)
    for tools in ([], [LOOKUP], [ANALYZE], [*TOOLS, LOOKUP], [*TOOLS, USE_TOOL, USE_TOOL],
                  [LOOKUP, {"name": "analyze_image"}], [LOOKUP, {**ANALYZE, "name": "prefix_analyze_image"}],
                  [*TOOLS, {**LOOKUP, "name": "UseTool"}]):
        stays(text, tools)


@pytest.mark.parametrize("where", [
    '"@"', "'@'", "`@`", "> @", "    @", "- @", "Example: @", "Example:\n\n@", "The model wrote:\n@",
    "Checking an example:\n@", "Do not run:\n@", "```json\n@\n```", "```\n@", "~~~json\n@", "@\nDone.",
    "Checking:@", "Checking:<tool>@", '@\n"</tool>"', "<tool>\n    @",
    "[\n@\n]", '{"result":\n@}', '<tool>\n<tool>@', "@\n@",
])
def test_shown_or_embedded_batch_never_runs(where):
    stays(where.replace("@", batch(SHORT, X)))


@pytest.mark.parametrize("end", [" </tool>", ", </tool>", "} </tool>", "]} extra </tool>", "]] </tool>",
                                 "] </tool> extra", "] </tool></tool>", "] , </tool>"])
def test_no_partial_or_extra_tail(end):
    stays(batch(X, SHORT, Y, end=end))


def test_disabled_batch_is_intact_and_nothing_inside_it_runs():
    markup = '<function=lookup></function> [Tool call: lookup] Arguments: {}'
    item = X.replace('"x"', json.dumps(markup))
    for text in (batch(X, SHORT), batch(literal(RAW), item), batch(X, Y)):
        assert split_tool_calls(text, TOOLS, allow_missing_args_open=False) == ([], text)
    stays(batch(literal(PATH), item))
    stays(json.dumps(batch(item)))
    check(batch(item), [json.loads(item)])


def test_ordinary_data_and_untagged_repair_are_unaffected():
    value = {"name": "lookup", "arguments": {"q": batch(SHORT, X)}}
    check(json.dumps({"tool_calls": [value]}), [value])
    check(batch(SHORT, end=", , ]"), [IMAGE])
    prose = "The closing tag is </tool>."
    check(batch(X, end="]}\n" + prose), [json.loads(X)], prose)
    stays("A literal </tool> in prose.")
    stays('{"tool_calls": [] </tool>')
    stays('{"tool_calls": </tool>')


@pytest.mark.parametrize("cut", range(1, len("</tool>")))
def test_partial_close_never_releases_siblings(cut):
    tail = "</tool>"[:cut]
    for end in ("] " + tail, "]}" + tail + "\r\n"):
        for items in ((literal(RAW), X, Y), (X, Y)):
            text = batch(*items, end=end)
            stays(text)
            assert split_tool_calls(text, TOOLS, allow_missing_args_open=False) == ([], text)
    item = X.replace('"x"', json.dumps('a "quote" ] ' + tail))
    check(batch(item, end="]}"), [json.loads(item)])
    check(batch(item), [json.loads(item)])


@pytest.mark.parametrize("where", ['[@]', '```json\n@\n```', 'Example: @', '{"sample": @}'])
def test_encoded_batch_in_an_example_never_runs_native_markup(where):
    item = X.replace('"x"', '"<function=lookup></function>"')
    for end in ("] </tool>", "] </tool"):
        quoted = json.dumps(batch(item, end=end))
        stays(where.replace("@", quoted))
        outer = {"name": "lookup", "arguments": {"q": json.loads(quoted)}}
        check(batch(json.dumps(outer), end="]}"), [outer])


def test_array_of_encoded_batches_does_not_rescan_every_suffix(monkeypatch):
    text = json.dumps([batch(X.replace('"x"', '"<function=lookup></function>"'))] * 64)
    scanned = 0
    strip = tools._strip_commas

    def counted(raw, **kwargs):
        nonlocal scanned
        scanned += len(raw)
        return strip(raw, **kwargs)

    monkeypatch.setattr(tools, "_strip_commas", counted)
    stays(text)
    assert scanned <= len(text)


@pytest.mark.parametrize("prose", [
    "**Note:** The closing tag is `</tool>`.", "- The closing tag is `</tool>`.",
    "`</tool>` is the closing tag.", "（结束标记是 </tool>。）", "The closing tag is </tool>",
    "[Note] Use `</tool>` to close it.",
])
def test_literal_terminator_after_complete_envelope(prose):
    text = batch(X, end="]}") + "\n" + prose
    check(text, [json.loads(X)], prose)
    calls, left = split_tool_calls(text, TOOLS, allow_missing_args_open=False)
    assert ([c.arguments for c in calls], left) == ([{"q": "x"}], prose)


@pytest.mark.parametrize("text", [
    batch(X, Y, end="]"), batch(X, Y, end=", ]}"), batch(X, "null", Y, end="]}"),
    batch(X, Y.replace("lookup", "unknown"), end="]}"), batch(X, X, end="]}"),
    batch(X, Y.replace('"y"', '"y","q":"z"'), end="]}"), batch(X, Y, end="]}, " + Z),
    batch(X, end="]}") + "\n" + batch(SHORT, Y, end="]"),
])
def test_tag_in_prose_never_releases_part_of_a_questionable_batch(text):
    for prose in ("The closing tag is </tool>.", "**Note:** `</tool>`."):
        reply = text + "\n" + prose
        stays(reply)
        assert split_tool_calls(reply, TOOLS, allow_missing_args_open=False) == ([], reply)


def test_a_note_does_not_turn_a_displayed_envelope_into_a_call():
    reply = batch(X, end="]}\n**Note:** The closing tag is `</tool>`.")
    for prefix in ("Example:", "I'll transcribe this:", "I'll check this JSON:"):
        stays(prefix + "\n" + reply)
    check(PROSE + "\n" + reply, [json.loads(X)], PROSE + "\n\n**Note:** The closing tag is `</tool>`.")


def test_dangling_separator_is_not_prose_after_a_complete_envelope():
    stays(batch(X, Y, end="]}, </tool>"))
    stays(batch(X, Y, end="]}\n, , </tool>"))


def test_quoted_tag_after_bad_sibling_is_not_an_argument_string():
    stays(batch(X, "null", Y, end=']}\nThe tag is "</tool>".'))


def test_normal_call_before_tag_prose_or_inside_existing_tags():
    ordinary = batch(X, end="]}")
    prose = "The tags are <tool>, </tool>."
    check(ordinary + "\n" + prose, [json.loads(X)], prose)
    check("<tool_calls>\n" + ordinary + "\n</tool_calls>", [json.loads(X)])
    check("<tool_call>\n" + ordinary + "\n</tool_call>", [json.loads(X)])


@pytest.mark.parametrize("prefix", [
    "Analyzing the screenshot:", "Checking the revised image:", "Looking at both attachments:",
    "I will inspect the image.", "I’ll compare the revised typography with the original design:",
    "After reviewing both revisions, let me trace the cache invalidation path. Something seems stale:",
    "The widgets aren't updating. I'll investigate why the preview is lagging:",
    "I’ll check if the new glyphs are showing up:", "I'll check `code`:",
    "Now let me look at `a.png` and the tray_show module.",
])
def test_plain_action_is_not_tied_to_the_subject_or_verb(prefix):
    for gap in ("\n", "\r\n\r\n<tool>"):
        check(prefix + gap + batch(SHORT, X), [IMAGE, json.loads(X)], prefix)


@pytest.mark.parametrize("prefix", [
    "I will not inspect the image.", "I'll never run this:", "Let me avoid running this:",
    "Don't run this. I'll check the image:", "I won't execute this. Let me check:",
    "I’ll check without running anything:", "I'll check the image. Do not execute:",
    "For example, I'll inspect the image:", "I will show a sample response:",
    "Let me illustrate how this works:", "Let me show what the call would look like:",
    "I'll inspect the image for illustration only:", "The previous assistant wrote, I'll inspect the image:",
    'He said "Let me inspect the image":', "‘I’ll inspect the image’:", "I'll check `{}`:",
    "# I'll inspect the image:", "Example:\n\nI'll inspect the image:",
    "I'll explain how to make the call:", "Let me give you a mock response:",
    "Instead of executing the call, I'll just print its JSON:",
    "Let me paste the failed call from the log for reference only:", "I'll transcribe the screenshot verbatim:",
    "Let me paraphrase the request:", "I will document the response:", "I'll check the image. Let me recap:",
    "I'll inspect the following JSON:", "Let me analyze this JSON payload:", "Checking the JSON for errors:",
    "I'll review the failed call from the log:", "Let me check what the model reported:",
    "The model replied, I'll check the image:", "Let me review the following function call:",
    "I'll compare the calls for reference only:", "I'll check the screenshot and paste its contents:",
    "I'll inspect the image. This isn't a real call:", "I'll check the image. Dry run only:",
    "I'll check the image. Here is the syntax:", "If I had permission, I would run this:",
    pytest.param("I will inspect " + "the " * 500 + "image:", id="over-limit"),
])
def test_an_action_phrase_does_not_override_example_guards(prefix):
    for gap in ("\n", "\n\n<tool>"):
        stays(prefix + gap + batch(SHORT, X))
