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

"""Pure helpers for chapter body revisions.

Everything in this module is side-effect free and depends only on the standard
library, so it can be unit-tested without a database or an object store.
"""

import difflib
import hashlib
import re
from dataclasses import dataclass, field
from typing import List

# Matches CJK unified ideographs (and common extensions) so that Chinese
# characters can be counted one-by-one instead of being treated as one word.
_CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff]")
# Matches runs of non-CJK "words" (letters/digits/apostrophes).
_WORD_PATTERN = re.compile(r"[^\s\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff]+")


def sha256_hex(content: str) -> str:
    """Return the SHA-256 hex digest of the UTF-8 encoded content."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def count_words(content: str) -> int:
    """Approximate word count that is friendly to CJK text.

    Every CJK character counts as one word; runs of non-CJK characters count as
    one word each. This mirrors how most novel editors display 字数.
    """
    if not content:
        return 0
    cjk = len(_CJK_PATTERN.findall(content))
    non_cjk = len([w for w in _WORD_PATTERN.findall(content) if w.strip()])
    return cjk + non_cjk


@dataclass
class RevisionDiff:
    """Structured difference between two chapter bodies."""

    old_label: str
    new_label: str
    unified_diff: str
    added_lines: int
    removed_lines: int
    changed: bool
    hunks: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "old_label": self.old_label,
            "new_label": self.new_label,
            "unified_diff": self.unified_diff,
            "added_lines": self.added_lines,
            "removed_lines": self.removed_lines,
            "changed": self.changed,
            "hunks": self.hunks,
        }


def _split_lines(text: str) -> List[str]:
    """Split into lines while keeping the comparison stable for trailing newlines."""
    return text.splitlines()


def compute_diff(old_text: str, new_text: str, old_label: str = "old", new_label: str = "new") -> RevisionDiff:
    """Compute a unified diff plus per-line statistics between two bodies."""
    old_text = old_text or ""
    new_text = new_text or ""

    old_lines = _split_lines(old_text)
    new_lines = _split_lines(new_text)

    diff_lines = list(difflib.unified_diff(old_lines, new_lines, fromfile=old_label, tofile=new_label, lineterm=""))
    unified_diff = "\n".join(diff_lines)

    added = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---"))

    hunks: List[dict] = []
    current: List[str] = []
    for line in diff_lines:
        if line.startswith("@@"):
            if current:
                hunks.append({"header": current[0], "lines": current[1:]})
            current = [line]
        elif current:
            current.append(line)
    if current:
        hunks.append({"header": current[0], "lines": current[1:]})

    return RevisionDiff(
        old_label=old_label,
        new_label=new_label,
        unified_diff=unified_diff,
        added_lines=added,
        removed_lines=removed,
        changed=old_text != new_text,
        hunks=hunks,
    )
