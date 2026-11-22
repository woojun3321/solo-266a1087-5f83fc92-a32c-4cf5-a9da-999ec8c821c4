import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "app"))

import engine  # noqa: E402
import importer  # noqa: E402

CSV_TEXT = """户号,Q1 设备来源,Q2 自购设备类型,Q3 自购台数,Q4 租赁方式,Q5 年费用
H1,自购,喷药机,2,,,
H2,租赁,喷药机,2,按年,8000
H3,自购,,,,,
"""

JUMPS = {
    "order": ["Q1", "Q2", "Q3", "Q4", "Q5"],
    "types": {"Q1": "single", "Q2": "single", "Q4": "single",
              "Q3": "number", "Q5": "number"},
    "options": {"Q1": ["自购", "租赁"], "Q2": ["喷药机", "采摘平台"],
                "Q4": ["按年", "按季"]},
    "jumps": {"Q1": {"自购": "Q2", "租赁": "Q4"},
              "Q2": {"采摘平台": "Q5"}},
}


def parse(csv_text=CSV_TEXT, jumps=JUMPS, encoding="utf-8"):
    return importer.parse(csv_text.encode(encoding),
                          json.dumps(jumps).encode("utf-8"))


def test_import_uses_only_reached_answers():
    definition, warnings, rows, _, _ = parse()
    stored = importer.to_import_answers(definition, rows)
    assert [q["id"] for q in definition] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    h2 = stored["H2"]
    assert h2 == {
        ((), "Q1"): "租赁",
        (("Q1",), "Q4"): "按年",
        (("Q1", "Q4"), "Q5"): "8000",
    }
    assert (("Q1",), "Q2") not in h2
    assert (("Q1", "Q4"), "Q3") not in h2


def test_import_stops_at_blank():
    definition, _, rows, _, _ = parse()
    stored = importer.to_import_answers(definition, rows)
    assert stored["H3"] == {((), "Q1"): "自购"}  # Q2 blank stops the walk


def test_import_tolerates_bom_and_gbk():
    definition, _, rows, _, _ = parse(encoding="gb18030")
    assert [row["household_no"] for row in rows] == ["H1", "H2", "H3"]
    assert rows[0]["answers"]["Q1"] == "自购"


def test_household_header_is_found_by_name():
    csv_text = "调查员,户号,Q1 设备来源\n张三,H9,租赁\n"
    definition, _, rows, _, _ = parse(csv_text)
    assert rows[0]["household_no"] == "H9"


def test_duplicate_households_keep_first():
    csv_text = "户号,Q1 设备来源\nH1,自购\nH1,租赁\n"
    definition, warnings, rows, _, _ = parse(csv_text)
    assert len(rows) == 1
    assert any("重复" in warning for warning in warnings)


def test_missing_column_is_reported():
    csv_text = "户号,Q1 设备来源,Q2 自购设备类型\nH1,自购,喷药机\n"
    definition, warnings, rows, _, _ = parse(csv_text)
    assert any("Q4" in warning for warning in warnings)


def test_unknown_option_is_kept_but_flagged():
    jumps = {"order": ["Q1"], "types": {"Q1": "single"},
             "options": {"Q1": ["自购", "租赁"]}, "jumps": {}}
    definition, _, rows, _, _ = parse("户号,Q1 设备来源\nH1,丢弃\n", jumps)
    # The value cannot be routed, so it stays on Q1 for the editor to fix.
    stored = importer.to_import_answers(definition, rows)
    assert stored["H1"] == {((), "Q1"): "丢弃"}
    steps = engine.walk_stored(definition, stored["H1"])
    assert steps[0]["invalid"] is True


def test_rule_list_shape():
    rules = [{"question": "Q1", "answer": "租赁", "target": "Q2"},
             {"question": "Q2", "answer": "x", "target": "Q3"}]
    data = {"jumps": {"Q1": {"自购": "Q2", "租赁": "Q3"},
                      "Q2": {"x": "Q3"}, "Q3": {}},
            "order": ["Q1", "Q2", "Q3"],
            "options": {"Q1": ["自购", "租赁"], "Q2": ["x"]}}
    del rules
    definition, _ = engine.build_definition(data, [], {})
    assert definition[0]["jumps"] == {"自购": "Q2", "租赁": "Q3"}


def test_bare_jump_table_without_order_uses_csv_columns():
    jumps = {"Q1": {"租赁": "Q3"}}
    csv_text = "户号,Q1 来源,Q2 型号,Q3 费用\nH1,租赁,喷药机,100\n"
    definition, _, rows, _, _ = parse(csv_text, jumps)
    assert [q["id"] for q in definition] == ["Q1", "Q2", "Q3"]
    stored = importer.to_import_answers(definition, rows)["H1"]
    assert stored == {((), "Q1"): "租赁", (("Q1",), "Q3"): "100"}


COLLIDING_JUMPS = {
    "order": ["Q1", "Q1 租赁", "Q3", "漏答题干"],
    "titles": {"Q1": "设备来源", "Q1 租赁": "租赁备注",
               "Q3": "年费用", "漏答题干": "漏答题干"},
    "types": {"Q1": "single", "Q1 租赁": "text",
              "Q3": "text", "漏答题干": "text"},
    "options": {"Q1": ["自购", "租赁"]},
    "jumps": {},
}


def test_exact_id_beats_shorter_id_plus_stem():
    definition, _, rows, _, _ = parse(
        "户号,Q1 租赁,Q3 年费用,漏答题干\nH1,备注,100,原话\n",
        COLLIDING_JUMPS)
    # "Q1 租赁" is a question id of its own, not "Q1" with a stem.
    assert rows[0]["answers"]["Q1 租赁"] == "备注"
    assert "Q1" not in rows[0]["answers"]


def test_ambiguous_id_and_stem_rejects_whole_batch():
    # Q1's title is 租赁 while another question's id is exactly "Q1 租赁":
    # the header cannot be attributed without guessing.
    jumps = {"order": ["Q1", "Q1 租赁"], "titles": {"Q1": "租赁",
                                                    "Q1 租赁": "租赁"},
             "types": {"Q1": "text", "Q1 租赁": "text"}, "jumps": {}}
    with pytest.raises(importer.HeaderConflict) as caught:
        parse("户号,Q1 租赁\nH1,a\n", jumps)
    message = str(caught.value)
    assert "第 2 列" in message
    assert "Q1 租赁" in message and "Q1" in message
    assert caught.value.conflicts


def test_ambiguous_header_rejects_whole_batch():
    csv_text = "户号,Q1 租赁,Q1 租赁,Q3 年费用\nH1,a,b,100\n"
    with pytest.raises(importer.HeaderConflict) as caught:
        parse(csv_text, COLLIDING_JUMPS)
    message = str(caught.value)
    assert "第 2 列" in message and "第 3 列" in message
    assert "Q1 租赁" in message
    assert caught.value.conflicts


def test_two_columns_for_one_question_rejects_batch():
    jumps = {"order": ["Q1"], "titles": {"Q1": "来源"},
             "types": {"Q1": "text"}, "jumps": {}}
    with pytest.raises(importer.HeaderConflict) as caught:
        parse("户号,Q1 来源,Q1 来源\nH1,a,b\n", jumps)
    assert "Q1" in str(caught.value)


def test_duplicate_titles_make_stem_only_header_ambiguous():
    jumps = {"order": ["Q1", "Q2"],
             "titles": {"Q1": "数据", "Q2": "数据"},
             "types": {"Q1": "text", "Q2": "text"}, "jumps": {}}
    with pytest.raises(importer.HeaderConflict):
        parse("户号,Q1 数据,Q2 数据,数据\nH1,a,b,c\n", jumps)


def test_statistics_titles_do_not_swallow_question_columns():
    jumps = {"order": ["Q1", "漏答题干"],
             "titles": {"Q1": "来源", "漏答题干": "漏答题干"},
             "types": {"Q1": "text", "漏答题干": "text"}, "jumps": {}}
    csv_text = ("户号,当前路径,已答题数,Q1 来源,漏答题干 漏答题干,"
                "首个漏答题,漏答题干\n"
                "H1,Q1 → 漏答题干,2,自购,原备注,,\n")
    definition, warnings, rows, _, _ = parse(csv_text, jumps)
    assert [q["id"] for q in definition] == ["Q1", "漏答题干"]
    assert rows[0]["answers"] == {"Q1": "自购", "漏答题干": "原备注"}


def test_analysis_headers_keep_readable_form_without_conflicts():
    definition, _, _, _, _ = parse()
    headers = importer.analysis_headers(definition)
    assert headers == [
        "Q1 设备来源", "Q2 自购设备类型", "Q3 自购台数", "Q4 租赁方式",
        "Q5 年费用"]


def test_analysis_headers_escape_only_conflicting_columns():
    jumps = {"order": ["Q1", "Q1 租赁", "Q2"],
             "titles": {"Q1": "租赁", "Q1 租赁": "租赁", "Q2": "年费用"},
             "types": {"Q1": "text", "Q1 租赁": "text", "Q2": "text"},
             "jumps": {}}
    definition = engine.build_definition(jumps, [], {})[0]
    headers = importer.analysis_headers(definition)
    # Q1's natural header would also be the literal id of "Q1 租赁", so it is
    # marked; the other columns keep the readable form.
    assert headers == ["[[Q1]] 租赁", "Q1 租赁 租赁", "Q2 年费用"]
    for question, header in zip(definition, headers):
        assert importer.header_candidates(header, definition) == \
            [question["id"]]
    for header in headers:
        assert importer.parse_escaped_header(header) is None or \
            header.startswith("[[")


def test_export_round_trip_with_reordered_columns():
    """A downloaded analysis CSV re-imports to the same answers."""
    import random
    definition, _, rows, _, _ = parse()
    original = importer.to_import_answers(definition, rows)
    headers = ["户号", "当前路径", "已答题数"] + \
        importer.analysis_headers(definition) + ["首个漏答题", "漏答题干"]
    order = list(range(len(headers)))
    random.Random(7).shuffle(order)
    lines = [",".join(headers[position] for position in order)]
    for row in rows:
        values = [row["household_no"], "", ""]
        values += [row["answers"].get(question["id"], "")
                   for question in definition]
        values += ["", ""]
        lines.append(",".join(values[position] for position in order))
    # A downloaded file carries the statistics columns; question columns must
    # still map one-to-one.
    reimported, warnings, new_rows, _, _ = parse(
        "\n".join(lines) + "\n", JUMPS)
    again = importer.to_import_answers(reimported, new_rows)
    assert again == original
    assert not any("忽略" in warning for warning in warnings)


def test_export_round_trip_keeps_first_missing_and_route():
    definition, _, rows, _, _ = parse()
    J = dict(JUMPS)
    stored = importer.to_import_answers(definition, rows)
    snapshot = {}
    for row in rows:
        steps = engine.walk_stored(definition, stored[row["household_no"]])
        missing = engine.first_missing(steps)
        snapshot[row["household_no"]] = (
            engine.route(steps),
            [(step["qid"], step["value"]) for step in steps
             if step["answered"]],
            missing["qid"] if missing else None,
            missing["title"] if missing else None)
    headers = importer.analysis_headers(definition)
    lines = [",".join(["户号", "当前路径", "已答题数"] + headers +
                      ["首个漏答题", "漏答题干"])]
    for row in rows:
        answers = stored[row["household_no"]]
        steps = engine.walk_stored(definition, answers)
        missing = engine.first_missing(steps)
        values = {step["qid"]: step["value"] for step in steps
                  if step["answered"]}
        lines.append(",".join(
            [row["household_no"], " → ".join(engine.route(steps)),
             str(len(values))] +
            [values.get(q["id"], "") for q in definition] +
            [missing["qid"] if missing else "",
             missing["title"] if missing else ""]))
    reimported, _, new_rows, _, _ = parse("\n".join(lines) + "\n", J)
    again = importer.to_import_answers(reimported, new_rows)
    for row in new_rows:
        steps = engine.walk_stored(reimported, again[row["household_no"]])
        missing = engine.first_missing(steps)
        assert snapshot[row["household_no"]] == (
            engine.route(steps),
            [(step["qid"], step["value"]) for step in steps
             if step["answered"]],
            missing["qid"] if missing else None,
            missing["title"] if missing else None)
