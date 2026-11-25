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

from aperag.novel.diff import compute_diff, count_words, sha256_hex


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
