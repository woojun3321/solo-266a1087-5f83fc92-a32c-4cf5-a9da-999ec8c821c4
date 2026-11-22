"""CSV parsing and questionnaire building from uploaded files."""

from __future__ import annotations

import csv
import io
import json
import re

import engine

HOUSEHOLD_HEADERS = ("户号", "户编号", "户主编号", "农户编号", "household_no",
                     "household", "household_id")
_SEPARATOR_CHARS = " \t\r\n\f\v:：、，,|/\\-—_（()"
_SEPARATORS = re.compile("[%s]+" % re.escape(_SEPARATOR_CHARS))
_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk")

# The analysis export always carries these headers.  A downloaded file may be
# uploaded again as a new batch, so the importer must recognise them as
# statistics rather than letting a question called e.g. "漏答题干" swallow the
# statistic column (and vice versa).
EXPORT_META_HEADERS = ("户号", "当前路径", "已答题数", "首个漏答题", "漏答题干")
_EXPORT_STAT_MARKERS = ("当前路径", "已答题数", "首个漏答题")

# When the ordinary "题号 题干" header cannot be attributed to exactly one
# question (for example because another question's id or title is the same
# string), the export qualifies the column with an explicit id marker.  The
# readable stem is kept beside it.
_ESCAPE_OPEN = "[["
_ESCAPE_CLOSE = "]]"


class ImportError_(ValueError):
    """An uploaded file cannot be imported."""


class HeaderConflict(ImportError_):
    """A CSV header cannot be attributed to exactly one question column.

    ``conflicts`` lists every ambiguity for display: ``{"header", "column"}``
    (1-based CSV position) plus ``candidates`` (competing question ids),
    ``titles`` (id -> title, for the message) and, when one question is
    covered by two columns, ``other_header``/``other_column``.
    """

    def __init__(self, message, conflicts=None):
        super().__init__(message)
        self.conflicts = conflicts or []


def _describe_conflicts(conflicts):
    parts = []
    for conflict in conflicts:
        if conflict.get("other_header") is not None:
            parts.append(
                "第 %d 列表头「%s」和第 %d 列表头「%s」都对应到题号 %s"
                % (conflict["column"], conflict["header"],
                   conflict["other_column"], conflict["other_header"],
                   "、".join(conflict["candidates"])))
        else:
            candidates = conflict["candidates"]
            details = []
            for qid in candidates:
                title = (conflict.get("titles") or {}).get(qid)
                if title and title != qid:
                    details.append("%s（题干「%s」）" % (qid, title))
                else:
                    details.append(qid)
            parts.append(
                "第 %d 列表头「%s」可对应到题号 %s"
                % (conflict["column"], conflict["header"],
                   "、".join(details)))
    return "；".join(parts)


def is_analysis_export(headers):
    """Whether ``headers`` look like a CSV downloaded from this app.

    The statistics columns are only reserved for such files; an original
    answer sheet is free to use ``漏答题干`` as a question title.  Requiring
    the three markers together avoids mistaking ordinary question columns for
    statistics by name alone.
    """
    cleaned = {_clean_header(header) for header in headers}
    return all(name in cleaned for name in _EXPORT_STAT_MARKERS)


def decode(raw):
    for encoding in _ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ImportError_("无法识别 CSV 编码，请另存为 UTF-8 或 GBK")


def read_csv(raw):
    text = decode(raw)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = [row for row in reader]
    if not rows:
        raise ImportError_("CSV 是空的")
    return rows


def _clean_header(header):
    return (header or "").replace("﻿", "").strip()


def find_household_column(headers):
    cleaned = [_clean_header(h) for h in headers]
    for position, header in enumerate(cleaned):
        lowered = header.lower()
        for candidate in HOUSEHOLD_HEADERS:
            if lowered == candidate.lower():
                return position
    for position, header in enumerate(cleaned):
        if "户号" in header or "编号" in header:
            return position
    return 0


def _escaped_header(qid, title):
    """Unambiguous export header that still shows the readable question stem."""
    return "%s%s%s %s" % (_ESCAPE_OPEN, qid, _ESCAPE_CLOSE, title)


def parse_escaped_header(header):
    """``[[Q1 租赁]] 租赁题干`` -> ``("Q1 租赁", "租赁题干")``, else ``None``.

    Only headers written by :func:`analysis_headers` use this form; it is how
    an analysis CSV disambiguates a question whose ordinary ``题号 题干``
    header would also match another question or a statistics column.
    """
    cleaned = _clean_header(header)
    if not (cleaned.startswith(_ESCAPE_OPEN) and _ESCAPE_CLOSE in cleaned):
        return None
    end = cleaned.index(_ESCAPE_CLOSE)
    qid = cleaned[len(_ESCAPE_OPEN):end].strip()
    title = cleaned[end + len(_ESCAPE_CLOSE):].strip()
    if not qid:
        return None
    return qid, title


def header_key(header):
    """``A1 设备来源`` -> ``("A1", "设备来源")``; ``设备来源`` -> ``(None, 设备来源)``."""
    escaped = parse_escaped_header(header)
    if escaped is not None:
        qid, title = escaped
        return qid, (title or qid)
    cleaned = _clean_header(header)
    parts = _SEPARATORS.split(cleaned, maxsplit=1)
    first = parts[0].strip()
    if parts[1:]:
        rest = cleaned[len(first):].strip()
        rest = rest.lstrip(_SEPARATOR_CHARS)
        return (first or None), rest.strip()
    return first or None, cleaned


def header_candidates(header, definition):
    """Every question id a header can be attributed to.

    The accepted forms are the ones original answer sheets use:

    * the exact question id (``Q1 租赁`` when that is the id);
    * ``题号 题干`` (``Q1 设备来源``, ``Q1：设备来源``), where the question
      title is used to tell a longer id from a shorter id plus a stem;
    * the bare title (``设备来源``).

    More than one candidate means the column's owner is not unique: e.g. with
    a question ``Q1`` titled ``租赁`` and another question whose id is exactly
    ``Q1 租赁``, the header ``Q1 租赁`` is both, so the caller rejects the
    batch instead of letting one answer overwrite the other.  An escaped
    export header ``[[题号]] 题干`` is unambiguous by construction.
    """
    columns = list(definition or [])
    ids = {column["id"] for column in columns}
    escaped = parse_escaped_header(header)
    if escaped is not None and escaped[0] in ids:
        return [escaped[0]]
    cleaned = _clean_header(header)

    exact = [column["id"] for column in columns if column["id"] == cleaned]
    title = [column["id"] for column in columns
             if (column.get("title") or "").strip() == cleaned and cleaned]
    strong = []
    weak = []
    for column in columns:
        qid = column["id"]
        if not cleaned.startswith(qid):
            continue
        rest = cleaned[len(qid):]
        if not rest or rest[0] not in _SEPARATOR_CHARS:
            continue
        stem = rest.lstrip(_SEPARATOR_CHARS).strip()
        if stem and stem == (column.get("title") or "").strip():
            strong.append(qid)
        else:
            weak.append(qid)

    candidates = []
    for group in (exact, strong, title, weak):
        for qid in group:
            if qid not in candidates:
                candidates.append(qid)
    if exact:
        # An exact id is the strongest reading.  A weak ``id + unrelated
        # stem`` reading is only plausible when no exact id exists, but a
        # stem that matches another question's title really is ambiguous.
        candidates = [qid for qid in candidates
                      if qid in exact or qid in strong or qid in title]
    elif strong or title:
        # ``id + its own title`` or ``bare title`` is precise; a longer id
        # must not be mistaken for the shorter id plus an arbitrary stem.
        candidates = [qid for qid in candidates if qid not in weak]
    return candidates


def question_id_for_header(header, definition):
    """Map a CSV header to a unique question id, or ``None``.

    Accepts the bare id, ``A1 设备来源``, ``A1：设备来源`` and the title.
    """
    candidates = header_candidates(header, definition)
    return candidates[0] if len(candidates) == 1 else None


def analysis_headers(definition):
    """Header row for the per-question columns of the analysis export.

    Non-conflicting questions keep the original ``题号 题干`` form.  A question
    whose natural header would be ambiguous on re-import (it also matches
    another question or a statistics column such as ``漏答题干``) is written
    with an explicit ``[[题号]] 题干`` marker instead, so the downloaded file
    can be uploaded again without guessing.
    """
    columns = [{"id": question["id"],
                "title": (question.get("title") or question["id"])}
               for question in definition]
    reserved = set(EXPORT_META_HEADERS)
    headers = []
    for question in definition:
        qid = question["id"]
        title = question.get("title") or qid
        natural = "%s %s" % (qid, title)
        if natural not in reserved and \
                header_candidates(natural, columns) == [qid]:
            headers.append(natural)
            continue
        escaped = _escaped_header(qid, title)
        if header_candidates(escaped, columns) == [qid]:
            headers.append(escaped)
            continue
        # The id itself contains the marker, so the escaped form cannot be
        # trusted.  Keep the readable header; re-importing will then report
        # the ambiguity instead of filing the answer under the wrong question.
        headers.append(natural)
    return headers


def read_json(raw):
    try:
        return json.loads(decode(raw))
    except (ValueError, TypeError) as error:
        raise ImportError_("JSON 跳题表解析失败: %s" % error)


def parse(raw_csv, raw_json, household_column=None):
    """Parse uploads into ``(definition, warnings, rows)``.

    ``rows`` is a list of ``{household_no, row_number, answers}`` where
    ``answers`` maps question id to the cell text.

    Besides an original answer sheet, the function accepts a CSV exported by
    this app and uploaded again as a new batch.  The export's statistics
    columns (``当前路径``, ``已答题数``, ``首个漏答题``, ``漏答题干``) are
    reserved and never treated as questions, so a question called
    ``漏答题干`` keeps its own column.

    Raises :class:`HeaderConflict` when a header matches more than one
    question: the whole batch is rejected so the column cannot silently
    overwrite another question's answer.
    """
    rows = read_csv(raw_csv)
    headers = [_clean_header(h) for h in rows[0]]
    if not any(headers):
        raise ImportError_("CSV 表头为空")

    household_position = (find_household_column(headers)
                          if household_column in (None, "")
                          else int(household_column))
    if household_position < 0 or household_position >= len(headers):
        raise ImportError_("户号列位置超出范围")
    if len(headers) < 2:
        raise ImportError_("CSV 至少需要户号列和一个题目列")

    data = read_json(raw_json) if raw_json else None

    # An analysis export carries statistics columns that are not questions.
    # Only a file that has them is treated as such, so an original answer
    # sheet may still use any of those words as a question stem.
    analysis_export = is_analysis_export(headers)
    reserved = set(EXPORT_META_HEADERS) if analysis_export else set()

    # Question order and titles come from the JSON when it declares them.
    # A bare jump table leaves the order to the CSV columns.
    json_columns = engine.json_columns(data) if data is not None else None
    if json_columns:
        columns = [{"id": column["id"],
                    "title": column["title"] or column["id"]}
                   for column in json_columns]
    else:
        columns = []
        for position, header in enumerate(headers):
            if position == household_position:
                continue
            if _clean_header(header) in reserved:
                continue
            key, title = header_key(header)
            columns.append({"id": key or title, "title": title})

    question_columns = [position for position, header in enumerate(headers)
                        if position != household_position
                        and _clean_header(header) not in reserved]
    column_map = {}
    conflicts = []
    by_qid = {}
    titles = {column["id"]: column.get("title") or column["id"]
              for column in columns}
    for position in question_columns:
        header = headers[position]
        cleaned = _clean_header(header)
        candidates = header_candidates(header, columns)
        if len(candidates) > 1:
            conflicts.append({"header": cleaned, "column": position + 1,
                              "candidates": candidates, "titles": titles})
            continue
        if not candidates:
            continue
        qid = candidates[0]
        if qid in by_qid:
            conflicts.append({
                "header": cleaned, "column": position + 1,
                "candidates": [qid], "other_header":
                    _clean_header(headers[by_qid[qid]]),
                "other_column": by_qid[qid] + 1,
            })
            continue
        by_qid[qid] = position
        column_map[position] = qid

    if conflicts:
        raise HeaderConflict(
            "列归属无法唯一确定：" + _describe_conflicts(conflicts),
            conflicts)

    if not column_map:
        raise ImportError_("CSV 中没有能对应到题号的列")

    parsed_rows = []
    observed = {}
    seen = set()
    warnings = []
    for row_number, raw_row in enumerate(rows[1:], start=1):
        if not any((cell or "").strip() for cell in raw_row):
            continue
        household_no = (raw_row[household_position]
                        if household_position < len(raw_row) else "").strip()
        if not household_no:
            warnings.append("CSV 第 %d 行缺少户号，已跳过" % (row_number + 1))
            continue
        if household_no in seen:
            warnings.append("户号 %s 重复出现，只保留第一次" % household_no)
            continue
        seen.add(household_no)
        answers = {}
        for position, qid in column_map.items():
            cell = (raw_row[position]
                    if position < len(raw_row) else "").strip()
            answers[qid] = cell
            if cell:
                observed.setdefault(qid, [])
                if cell not in observed[qid]:
                    observed[qid].append(cell)
        parsed_rows.append({
            "household_no": household_no,
            "row_number": row_number,
            "answers": answers,
        })

    if not parsed_rows:
        raise ImportError_("CSV 中没有数据行")

    column_definitions = [{"id": qid, "title": header_key(
        next(header for position, header in enumerate(headers)
             if column_map.get(position) == qid))[1] or qid}
        for qid in dict.fromkeys(column_map.values())]

    if data is None:
        definition = engine.build_definition_from_columns(column_definitions)
        warnings.append("未上传 JSON 跳题表：按 CSV 列顺序生成纯文本问卷")
    else:
        try:
            definition, build_warnings = engine.build_definition(
                data, column_definitions, observed)
        except engine.DefinitionError as error:
            raise ImportError_(str(error))
        warnings.extend(build_warnings)

    return definition, warnings, parsed_rows, household_position, headers


def to_import_answers(definition, rows):
    """Key answers by ``(prefix, qid)`` using the routing rules."""
    stored = {}
    for row in rows:
        _, answers = engine.import_row(definition, row["answers"])
        stored[row["household_no"]] = answers
    return stored
