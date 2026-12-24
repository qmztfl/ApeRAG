# Copyright 2025 ApeCloud, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for the pure revision helpers in ``aperag.novel.diff``."""

import hashlib

from aperag.novel.diff import (
    RevisionDiff,
    compute_changed_old_lines,
    compute_diff,
    compute_unchanged_spans,
    count_words,
    is_large_rewrite,
    sha256_hex,
)


def test_sha256_hex_matches_hashlib():
    assert sha256_hex("hello") == hashlib.sha256(b"hello").hexdigest()
    assert len(sha256_hex("")) == 64


def test_count_words_cjk_and_latin():
    assert count_words("") == 0
    assert count_words("你好世界") == 4
    assert count_words("hello world") == 2
    assert count_words("你好 hello 世界") == 5  # 4 CJK + 1 latin word


def test_compute_diff_detects_changes():
    old = "line one\nline two\nline three"
    new = "line one\nline two changed\nline three\nline four"

    diff = compute_diff(old, new)

    assert diff.changed is True
    assert diff.added_lines >= 1
    assert diff.removed_lines >= 1
    assert "line two changed" in diff.unified_diff
    assert diff.to_dict()["changed"] is True


def test_compute_diff_identical_content():
    diff = compute_diff("same content", "same content")

    assert diff.changed is False
    assert diff.added_lines == 0
    assert diff.removed_lines == 0
    assert diff.unified_diff == ""
    assert diff.hunks == []


def test_compute_diff_labels():
    diff = compute_diff("a", "b", old_label="revision:1", new_label="revision:2")
    assert "revision:1" in diff.unified_diff
    assert "revision:2" in diff.unified_diff


# --------------------------------------------------------------------------- #
# Statistics
# --------------------------------------------------------------------------- #
def test_compute_diff_pure_addition_counts_exactly():
    diff = compute_diff("a\nb", "a\nb\nc")

    assert diff.changed is True
    assert diff.added_lines == 1
    assert diff.removed_lines == 0
    assert diff.unified_diff.splitlines()[-1] == "+c"
    assert diff.hunks[0]["header"] == "@@ -1,2 +1,3 @@"


def test_compute_diff_pure_removal_counts_exactly():
    diff = compute_diff("a\nb\nc", "a\nb")

    assert diff.changed is True
    assert diff.added_lines == 0
    assert diff.removed_lines == 1
    assert diff.unified_diff.splitlines()[-1] == "-c"
    assert diff.hunks[0]["header"] == "@@ -1,3 +1,2 @@"


def test_compute_diff_single_line_replacement_counts_exactly():
    diff = compute_diff("a\nold\nz", "a\nnew\nz")

    assert diff.changed is True
    assert diff.added_lines == 1
    assert diff.removed_lines == 1
    assert diff.hunks[0]["header"] == "@@ -1,3 +1,3 @@"
    assert diff.hunks[0]["lines"] == [" a", "-old", "+new", " z"]


def test_compute_diff_multi_line_replacement_counts_exactly():
    diff = compute_diff("a\nold1\nold2\nold3\nz", "a\nnew1\nnew2\nz")

    assert diff.changed is True
    assert diff.added_lines == 2
    assert diff.removed_lines == 3
    assert diff.hunks[0]["header"] == "@@ -1,5 +1,4 @@"


def test_compute_diff_changed_flag_follows_the_bodies():
    same = compute_diff("body\nline", "body\nline")
    different = compute_diff("body\nline", "body\nline changed")

    assert same.changed is False
    assert different.changed is True


# --------------------------------------------------------------------------- #
# Multiple hunks
# --------------------------------------------------------------------------- #
MULTI_HUNK_OLD = "h1\nc2\nc3\nk4\nk5\nk6\nk7\nk8\nk9\nh10\nt11"
MULTI_HUNK_NEW = "H1\nc2\nc3\nk4\nk5\nk6\nk7\nk8\nk9\nH10\nt11"


def test_compute_diff_splits_two_separated_changes_into_two_hunks():
    diff = compute_diff(MULTI_HUNK_OLD, MULTI_HUNK_NEW)

    assert len(diff.hunks) == 2
    assert [hunk["header"] for hunk in diff.hunks] == [
        "@@ -1,4 +1,4 @@",
        "@@ -7,5 +7,5 @@",
    ]
    assert diff.hunks[0]["lines"] == ["-h1", "+H1", " c2", " c3", " k4"]
    assert diff.hunks[1]["lines"] == [" k7", " k8", " k9", "-h10", "+H10", " t11"]


def test_compute_diff_hunk_lines_exclude_headers_and_file_markers():
    diff = compute_diff(MULTI_HUNK_OLD, MULTI_HUNK_NEW)

    for hunk in diff.hunks:
        assert not any(line.startswith("@@") for line in hunk["lines"])
        assert not any(line.startswith("---") for line in hunk["lines"])
        assert not any(line.startswith("+++") for line in hunk["lines"])


def test_compute_diff_hunk_order_matches_the_unified_diff_text():
    diff = compute_diff(MULTI_HUNK_OLD, MULTI_HUNK_NEW)

    positions = [diff.unified_diff.splitlines().index(hunk["header"]) for hunk in diff.hunks]
    assert positions == sorted(positions)


def test_compute_diff_hunks_do_not_mix_their_content():
    diff = compute_diff(MULTI_HUNK_OLD, MULTI_HUNK_NEW)

    first_lines, second_lines = (hunk["lines"] for hunk in diff.hunks)
    assert "+H1" in first_lines and "+H1" not in second_lines
    assert "+H10" in second_lines and "+H10" not in first_lines
    assert "h10" not in "".join(first_lines)


def test_compute_diff_counts_added_and_removed_lines_per_hunk():
    diff = compute_diff(MULTI_HUNK_OLD, MULTI_HUNK_NEW)

    per_hunk = [
        (
            sum(1 for line in hunk["lines"] if line.startswith("+")),
            sum(1 for line in hunk["lines"] if line.startswith("-")),
        )
        for hunk in diff.hunks
    ]
    assert per_hunk == [(1, 1), (1, 1)]
    assert sum(added for added, _ in per_hunk) == diff.added_lines
    assert sum(removed for _, removed in per_hunk) == diff.removed_lines


# --------------------------------------------------------------------------- #
# Empty bodies and blank lines
# --------------------------------------------------------------------------- #
def test_compute_diff_empty_bodies_are_identical():
    diff = compute_diff("", "")

    assert diff.changed is False
    assert diff.unified_diff == ""
    assert diff.added_lines == 0
    assert diff.removed_lines == 0
    assert diff.hunks == []


def test_compute_diff_empty_to_non_empty_body():
    diff = compute_diff("", "content")

    assert diff.changed is True
    assert diff.added_lines == 1
    assert diff.removed_lines == 0
    assert diff.hunks == [{"header": "@@ -0,0 +1 @@", "lines": ["+content"]}]


def test_compute_diff_non_empty_to_empty_body():
    diff = compute_diff("content", "")

    assert diff.changed is True
    assert diff.added_lines == 0
    assert diff.removed_lines == 1
    assert diff.hunks == [{"header": "@@ -1 +0,0 @@", "lines": ["-content"]}]


def test_compute_diff_single_newline_against_empty_body():
    diff = compute_diff("\n", "")

    # ``"\n".splitlines()`` is one blank line, so it is removed as a line.
    assert diff.changed is True
    assert diff.added_lines == 0
    assert diff.removed_lines == 1
    assert diff.hunks[0]["header"] == "@@ -1 +0,0 @@"
    assert diff.hunks[0]["lines"] == ["-"]


def test_compute_diff_consecutive_blank_lines_are_counted_as_lines():
    diff = compute_diff("\n\n", "\n")
    assert diff.removed_lines == 1
    assert diff.hunks[0]["lines"] == [" ", "-"]

    diff = compute_diff("a\n\n\nb", "a\nb")
    assert diff.removed_lines == 2
    assert diff.added_lines == 0
    assert diff.hunks[0]["lines"] == [" a", "-", "-", " b"]


def test_compute_diff_trailing_newline_is_not_a_line_difference():
    # ``splitlines()`` treats "a\n" and "a" as the same single line, so the
    # line diff is empty. ``changed`` still reflects the raw body comparison.
    diff = compute_diff("a\n", "a")

    assert diff.changed is True
    assert diff.unified_diff == ""
    assert diff.added_lines == 0
    assert diff.removed_lines == 0
    assert diff.hunks == []


def test_compute_diff_keeps_trailing_newline_differences_out_of_line_diff():
    diff = compute_diff("a\nb\n", "a\nc\n")

    assert diff.changed is True
    assert diff.added_lines == 1
    assert diff.removed_lines == 1
    assert diff.hunks[0]["lines"] == [" a", "-b", "+c"]


# --------------------------------------------------------------------------- #
# Chinese and special characters
# --------------------------------------------------------------------------- #
def test_compute_diff_preserves_chinese_punctuation_emoji_and_markup():
    old = "第一章 雪夜\n他说：“旧台词。”\n# 标题\n- 列表项\n"
    new = '第一章 雪夜\n他说：“新台词！”🚀\n# 标题\n- 列表项\n<div class="tag">文本</div>\n路径 C:\\novel\\第一章.md\n'

    diff = compute_diff(old, new)

    assert diff.changed is True
    assert diff.added_lines == 3
    assert diff.removed_lines == 1
    assert diff.hunks[0]["header"] == "@@ -1,4 +1,6 @@"
    assert diff.hunks[0]["lines"] == [
        " 第一章 雪夜",
        "-他说：“旧台词。”",
        "+他说：“新台词！”🚀",
        " # 标题",
        " - 列表项",
        '+<div class="tag">文本</div>',
        "+路径 C:\\novel\\第一章.md",
    ]
    assert "🚀" in diff.unified_diff


def test_compute_diff_escapes_nothing_for_backslashes_and_quotes():
    diff = compute_diff('path "a"\\b', 'path "c"\\d')

    assert diff.hunks[0]["lines"] == ['-path "a"\\b', '+path "c"\\d']


# --------------------------------------------------------------------------- #
# Hunk context and prefixes
# --------------------------------------------------------------------------- #
def test_compute_diff_uses_three_lines_of_context_by_default():
    old = "\n".join(f"l{i}" for i in range(1, 11))
    new = "\n".join(["l1", "l2", "l3", "l4", "NEW", "l6", "l7", "l8", "l9", "l10"])

    diff = compute_diff(old, new)

    assert len(diff.hunks) == 1
    assert diff.hunks[0]["header"] == "@@ -2,7 +2,7 @@"
    assert diff.hunks[0]["lines"] == [
        " l2",
        " l3",
        " l4",
        "-l5",
        "+NEW",
        " l6",
        " l7",
        " l8",
    ]


def test_compute_diff_prefixes_context_removed_and_added_lines():
    diff = compute_diff("a\nold\nz", "a\nnew\nz")

    lines = diff.hunks[0]["lines"]
    assert lines[0].startswith(" ")
    assert lines[1].startswith("-")
    assert lines[2].startswith("+")
    assert diff.hunks[0]["header"].startswith("@@")


def test_compute_diff_identical_body_never_creates_an_empty_hunk():
    diff = compute_diff("same\nbody", "same\nbody")

    assert diff.hunks == []
    # The file markers never leak into the hunk list either.
    assert diff.unified_diff == ""


# --------------------------------------------------------------------------- #
# Statistics vs. hunk contents
# --------------------------------------------------------------------------- #
def test_compute_diff_statistics_match_hunk_line_prefixes():
    old = "keep1\nold1\nold2\nc1\nc2\nc3\nc4\nc5\nc6\nold3\nkeep2"
    new = "keep1\nnew1\nc1\nc2\nc3\nc4\nc5\nc6\nold3\nkeep2\nnew2\nnew3"

    diff = compute_diff(old, new)
    added = sum(1 for hunk in diff.hunks for line in hunk["lines"] if line.startswith("+"))
    removed = sum(1 for hunk in diff.hunks for line in hunk["lines"] if line.startswith("-"))

    assert diff.added_lines == added == 3
    assert diff.removed_lines == removed == 2
    # File markers are filtered out of the statistics.
    assert diff.added_lines != len([line for line in diff.unified_diff.splitlines() if line.startswith("+")])
    assert diff.removed_lines != len([line for line in diff.unified_diff.splitlines() if line.startswith("-")])


# --------------------------------------------------------------------------- #
# RevisionDiff serialization
# --------------------------------------------------------------------------- #
def test_revision_diff_to_dict_contains_only_the_public_fields():
    diff = compute_diff(MULTI_HUNK_OLD, MULTI_HUNK_NEW)
    payload = diff.to_dict()

    assert set(payload) == {
        "old_label",
        "new_label",
        "unified_diff",
        "added_lines",
        "removed_lines",
        "changed",
        "hunks",
    }
    assert payload == {
        "old_label": diff.old_label,
        "new_label": diff.new_label,
        "unified_diff": diff.unified_diff,
        "added_lines": diff.added_lines,
        "removed_lines": diff.removed_lines,
        "changed": diff.changed,
        "hunks": diff.hunks,
    }
    assert "content" not in payload
    assert "content_path" not in payload


def test_revision_diff_to_dict_preserves_hunk_order():
    payload = compute_diff(MULTI_HUNK_OLD, MULTI_HUNK_NEW).to_dict()

    assert [hunk["header"] for hunk in payload["hunks"]] == [
        "@@ -1,4 +1,4 @@",
        "@@ -7,5 +7,5 @@",
    ]
    assert payload["hunks"][0]["lines"][0] == "-h1"


def test_revision_diff_to_dict_serializes_empty_hunks_as_a_list():
    manual = RevisionDiff(
        old_label="old",
        new_label="new",
        unified_diff="",
        added_lines=0,
        removed_lines=0,
        changed=False,
    )
    payload = manual.to_dict()

    assert payload["hunks"] == []
    assert payload["changed"] is False


# --------------------------------------------------------------------------- #
# Incremental invalidation helpers (M2.7.5a)
# --------------------------------------------------------------------------- #
def test_compute_unchanged_spans_maps_line_numbers_to_old_offsets():
    old = "第一行\n第二行\n第三行"
    new = "第一行\n第二行\n第三行改"

    spans = compute_unchanged_spans(old, new)

    # Everything before the edited last line is unchanged: "第一行\n第二行\n".
    assert spans == [(0, old.index("第三行"))]
    assert old[spans[0][0] : spans[0][1]] == "第一行\n第二行\n"


def test_compute_unchanged_spans_returns_whole_body_when_identical():
    assert compute_unchanged_spans("同一段正文", "同一段正文") == [(0, len("同一段正文"))]


def test_compute_unchanged_spans_never_maps_a_repeated_quote_to_a_changed_line():
    old = "重复句\n中间行\n重复句 结尾"
    new = "重复句\n中间行\n完全改写"

    spans = compute_unchanged_spans(old, new)

    # The unchanged span covers lines 1-2 only; the second "重复句" lives in the
    # changed line and must stay outside it, even though the text is identical.
    second = old.index("重复句", old.index("重复句") + 1)
    assert spans == [(0, old.index("重复句 结尾"))]
    assert second >= spans[0][1]


def test_compute_changed_old_lines_uses_hunk_headers():
    old = "a\nb\nc"
    new = "a\nB\nc"

    changed = compute_changed_old_lines(compute_diff(old, new))

    assert changed == {1}


def test_is_large_rewrite_requires_both_size_and_ratio():
    old = "\n".join(f"旧行{index}" for index in range(300))
    new = "\n".join(f"新行{index}" for index in range(5))
    assert is_large_rewrite(compute_diff(old, new), new) is True

    small_old = "甲\n乙"
    small_new = "丙\n丁"
    assert is_large_rewrite(compute_diff(small_old, small_new), small_new) is False
