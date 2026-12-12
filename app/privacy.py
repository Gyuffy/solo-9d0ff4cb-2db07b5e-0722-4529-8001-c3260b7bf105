"""发布判定的核心逻辑：穷举所有与公开标注相容的完整分工（错排）。

判定规则（见 README「判定模型」）：
一组标注可以发布，当且仅当对 *每一位* 作者 a，都存在至少两种与全部
*公开过的* 标注相容的完整分工（每名作者评且仅评一篇别人的文章，即
reviewer -> author 的错排），并且这两种分工里点评 a 文章的人不同。

等价地说：每位作者，其点评人在相容分工中至少有两个不同的可能人选。

n 在 4~9 之间，直接回溯枚举错排即可（!9 ≈ 13 万，配合标注约束剪枝
规模更小）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class LabelConstraint:
    """一条对「点评 author_id 文章的人」的属性约束。"""

    author_id: str
    kind: str  # "grade" 或 "club"
    value: str


def _build_allowed(
    n: int,
    index: dict[str, int],
    grades: Sequence[str],
    clubs: Sequence[str],
    constraints: Sequence[LabelConstraint],
) -> list[set[int]]:
    """计算每位作者文章的「可能点评人」集合（只看标注，不看整体错排）。"""
    allowed: list[set[int]] = [set(range(n)) for _ in range(n)]
    for c in constraints:
        ai = index[c.author_id]
        attr = grades if c.kind == "grade" else clubs
        kept = {ri for ri in range(n) if attr[ri] == c.value}
        allowed[ai] &= kept
        if not allowed[ai]:
            break
    return allowed


def is_safe(
    member_ids: Sequence[str],
    grades: Sequence[str],
    clubs: Sequence[str],
    constraints: Sequence[LabelConstraint],
) -> bool:
    """判定给定标注集合是否满足「每位作者都有两种点评人不同的分工」。"""
    n = len(member_ids)
    index = {mid: i for i, mid in enumerate(member_ids)}
    allowed = _build_allowed(n, index, grades, clubs, constraints)

    # 任何一位作者连一个候选点评人都没有 -> 无解，必然不安全
    if any(len(domain) == 0 for domain in allowed):
        return False

    # possible[a]：在所有相容错排中，点评过 a 文章的人（的下标）
    possible: list[set[int]] = [set() for _ in range(n)]

    order = sorted(range(n), key=lambda a: len(allowed[a]))
    used = [False] * n
    assignment: dict[int, int] = {}  # author -> reviewer

    def forward_check(pos: int) -> bool:
        """未分配的作者必须还剩至少一个未被占用的候选点评人。"""
        for k in range(pos + 1, n):
            a = order[k]
            if all(used[r] for r in allowed[a]):
                return False
        return True

    def backtrack(pos: int) -> None:
        if pos == n:
            for a, r in assignment.items():
                possible[a].add(r)
            return

        author = order[pos]
        for reviewer in allowed[author]:
            if used[reviewer]:
                continue
            used[reviewer] = True
            assignment[author] = reviewer
            if forward_check(pos):
                backtrack(pos + 1)
            del assignment[author]
            used[reviewer] = False

            # 一旦每位作者都已见过至少两个不同的可能点评人，结论已定
            if all(len(s) >= 2 for s in possible):
                return

    backtrack(0)
    return all(len(s) >= 2 for s in possible)
