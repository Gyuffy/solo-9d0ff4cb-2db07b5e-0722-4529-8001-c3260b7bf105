"""互评公示 API。

角色：
- 公示接口（GET /groups/{gid}/publication）只返回作者、评语、当前挂出的标注；
- 编辑接口可以录入名册/分工/评语、逐项添加或撤下标注，并查看公开历史。

发布判定见 :mod:`app.privacy`；标注撤下后仍计入「公开过的标注」，
历史落盘在 SQLite 中，重启不变。
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import db
from .privacy import LabelConstraint, is_safe

LabelKind = Literal["grade", "club"]


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="互评公示 API",
    description=(
        "录入名册与互评分工，按「每位作者都有两种点评人不同的完整分工」"
        "的标准决定标注能否公示。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# ---------------- 数据模型 ----------------


class MemberIn(BaseModel):
    member_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    grade: str = Field(min_length=1, description="年级")
    club: str = Field(min_length=1, description="社团")


class AssignmentIn(BaseModel):
    reviewer_id: str = Field(min_length=1)
    author_id: str = Field(min_length=1)
    comment: str = Field(min_length=1)


class GroupIn(BaseModel):
    name: str = Field(min_length=1)
    members: list[MemberIn] = Field(min_length=4, max_length=9)
    assignments: list[AssignmentIn] = Field(min_length=4, max_length=9)


class LabelIn(BaseModel):
    author_id: str = Field(min_length=1)
    kind: LabelKind
    # 可选：不给则按实际点评人的年级/社团自动取值；给了则必须与实际一致
    value: str | None = Field(default=None, min_length=1)


class LabelsIn(BaseModel):
    labels: list[LabelIn] = Field(min_length=1)


# ---------------- 校验与组装 ----------------


def _validate_group_payload(
    payload: GroupIn,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    members = payload.members
    ids = [m.member_id for m in members]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "member_id 必须唯一")

    member_by_id = {m.member_id: m.model_dump() for m in members}
    n = len(members)
    if not (4 <= n <= 9):
        raise HTTPException(422, "每组人数需在 4~9 人之间")

    assignments = payload.assignments
    if len(assignments) != n:
        raise HTTPException(422, "每人一篇且每篇恰有一评：分工条数必须等于人数")

    reviewers: set[str] = set()
    authors: set[str] = set()
    for a in assignments:
        if a.reviewer_id not in member_by_id or a.author_id not in member_by_id:
            raise HTTPException(422, f"分工引用了名册之外的成员：{a}")
        if a.reviewer_id == a.author_id:
            raise HTTPException(422, "不能点评自己的文章")
        if a.reviewer_id in reviewers:
            raise HTTPException(422, f"{a.reviewer_id} 点评了多篇，每人只评一篇")
        if a.author_id in authors:
            raise HTTPException(422, f"{a.author_id} 的文章收到多条评语，每篇恰有一评")
        reviewers.add(a.reviewer_id)
        authors.add(a.author_id)

    if reviewers != set(ids) or authors != set(ids):
        raise HTTPException(422, "分工必须覆盖全体成员：每人写一篇、评别人一篇")

    ordered_members = [
        {**m.model_dump(), "ord": i} for i, m in enumerate(members)
    ]
    return ordered_members, member_by_id, [a.model_dump() for a in assignments]


def _label_constraints(rows: list[dict[str, Any]]) -> list[LabelConstraint]:
    # 撤下的标注（active=0）同样计入「公开过的标注」
    return [
        LabelConstraint(author_id=r["author_id"], kind=r["kind"], value=r["value"])
        for r in rows
    ]


def _check_safe(conn: Any, gid: str, members: list[dict[str, Any]]) -> bool:
    labels = db.get_labels(conn, gid)
    return is_safe(
        member_ids=[m["member_id"] for m in members],
        grades=[m["grade"] for m in members],
        clubs=[m["club"] for m in members],
        constraints=_label_constraints(labels),
    )


def _serialize_label(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "author_id": row["author_id"],
        "kind": row["kind"],
        "value": row["value"],
        "active": bool(row["active"]),
        "created_at": row["created_at"],
        "removed_at": row["removed_at"],
    }


# ---------------- 路由：建组 ----------------


@app.post("/groups", status_code=201)
def create_group(payload: GroupIn) -> dict[str, Any]:
    ordered_members, _, assignments = _validate_group_payload(payload)
    gid = uuid.uuid4().hex

    with db._lock, db.get_conn() as conn:  # noqa: SLF001
        if db.get_group(conn, gid):  # 极小概率，兜底
            raise HTTPException(500, "id 冲突，请重试")
        db.create_group(conn, gid, payload.name, ordered_members, assignments)
        group = db.get_group(conn, gid)

    return {"group": group, "gid": gid}


# ---------------- 路由：读取 ----------------


@app.get("/groups")
def groups_index() -> dict[str, Any]:
    with db.get_conn() as conn:
        return {"groups": db.list_groups(conn)}


def _load_group_or_404(conn: Any, gid: str) -> dict[str, Any]:
    group = db.get_group(conn, gid)
    if group is None:
        raise HTTPException(404, "小组不存在")
    return group


@app.get("/groups/{gid}/publication")
def get_publication(gid: str) -> dict[str, Any]:
    """公示视图：只有作者、评语和当前挂出的标注。"""
    with db.get_conn() as conn:
        group = _load_group_or_404(conn, gid)
        members = db.get_members(conn, gid)
        assignments = db.get_assignments(conn, gid)
        labels = [r for r in db.get_labels(conn, gid) if r["active"]]

    name_by_id = {m["member_id"]: m["name"] for m in members}
    active_by_author: dict[str, list[dict[str, Any]]] = {}
    for row in labels:
        active_by_author.setdefault(row["author_id"], []).append(_serialize_label(row))

    entries = []
    for a in assignments:
        entries.append(
            {
                "author_id": a["author_id"],
                "author_name": name_by_id[a["author_id"]],
                "comment": a["comment"],
                "labels": active_by_author.get(a["author_id"], []),
            }
        )
    return {"gid": gid, "name": group["name"], "entries": entries}


@app.get("/groups/{gid}")
def get_group_detail(gid: str) -> dict[str, Any]:
    """编辑视图：名册、实际分工/评语、全部标注（含撤下历史）。"""
    with db.get_conn() as conn:
        group = _load_group_or_404(conn, gid)
        members = db.get_members(conn, gid)
        assignments = db.get_assignments(conn, gid)
        labels = db.get_labels(conn, gid)

    name_by_id = {m["member_id"]: m["name"] for m in members}
    return {
        "group": group,
        "roster": members,
        "assignments": [
            {
                **a,
                "reviewer_name": name_by_id[a["reviewer_id"]],
                "author_name": name_by_id[a["author_id"]],
            }
            for a in assignments
        ],
        "labels": [_serialize_label(r) for r in labels],
    }


@app.get("/groups/{gid}/labels")
def list_labels(gid: str) -> dict[str, Any]:
    """标注历史：撤下的标注仍列出并标记 active=false。"""
    with db.get_conn() as conn:
        _load_group_or_404(conn, gid)
        rows = db.get_labels(conn, gid)
    return {"gid": gid, "labels": [_serialize_label(r) for r in rows]}


# ---------------- 路由：添加标注（逐项 / 批量） ----------------


@app.post("/groups/{gid}/labels")
def add_labels(gid: str, payload: LabelsIn) -> dict[str, Any]:
    """按提交顺序逐条尝试；任一标注会破坏发布条件就拒绝，公示不变。

    两条标注单独可发、合发会暴露身份时，同时提交只会挂上先通过的一条。
    """
    with db._lock, db.get_conn() as conn:  # noqa: SLF001
        _load_group_or_404(conn, gid)
        members = db.get_members(conn, gid)
        member_by_id = {m["member_id"]: m for m in members}
        assignments = db.get_assignments(conn, gid)
        reviewer_of = {a["author_id"]: a["reviewer_id"] for a in assignments}

        # 先做结构校验（整批不合法直接 4xx，公示不变）
        for item in payload.labels:
            if item.author_id not in member_by_id:
                raise HTTPException(422, f"作者不存在：{item.author_id}")
            actual_reviewer = member_by_id[reviewer_of[item.author_id]]
            actual_value = (
                actual_reviewer["grade"]
                if item.kind == "grade"
                else actual_reviewer["club"]
            )
            if item.value is not None and item.value != actual_value:
                raise HTTPException(
                    400,
                    f"标注值与实际点评人的{item.kind}不符："
                    f"author_id={item.author_id}",
                )

        accepted: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []

        for item in payload.labels:
            actual_reviewer = member_by_id[reviewer_of[item.author_id]]
            value = item.value or (
                actual_reviewer["grade"]
                if item.kind == "grade"
                else actual_reviewer["club"]
            )

            existing = db.find_label(conn, gid, item.author_id, item.kind)
            if existing is not None and existing["active"]:
                # 已挂出的相同标注：幂等，直接视为通过，不改变公示
                if existing["value"] == value:
                    accepted.append(_serialize_label(existing))
                    continue
                raise HTTPException(
                    409,
                    f"该文章已存在同类型({item.kind})且取值不同的挂出标注",
                )

            if existing is not None:
                # 曾公开后撤下：重新挂出不引入新约束，安全状态不变，直接恢复
                if existing["value"] != value:
                    raise HTTPException(
                        409,
                        "该类型标注曾以不同取值公开，历史标注不可改值",
                    )
                row = db.reactivate_label(conn, existing["id"])
                accepted.append(_serialize_label(row))
                continue

            # 新标注：先插入再用「全部公开过的标注」做判定，
            # 不通过则硬删除——被拒绝的标注从未公开，不进入历史
            row = db.insert_label(conn, gid, item.author_id, item.kind, value)
            if _check_safe(conn, gid, members):
                accepted.append(_serialize_label(row))
            else:
                db.delete_label(conn, row["id"])
                rejected.append(
                    {
                        "author_id": item.author_id,
                        "kind": item.kind,
                        "value": value,
                        "reason": "would_identity_reviewer",
                    }
                )

        return {
            "gid": gid,
            "accepted": accepted,
            "rejected": rejected,
            "accepted_count": len(accepted),
            "rejected_count": len(rejected),
        }


# ---------------- 路由：撤下标注 ----------------


@app.delete("/groups/{gid}/labels/{label_id}", status_code=200)
def remove_label(gid: str, label_id: int) -> dict[str, Any]:
    """撤下标注。撤下后仍属于「公开过的标注」，继续参与发布判定。"""
    with db._lock, db.get_conn() as conn:  # noqa: SLF001
        _load_group_or_404(conn, gid)
        rows = db.get_labels(conn, gid)
        target = next((r for r in rows if r["id"] == label_id), None)
        if target is None:
            raise HTTPException(404, "标注不存在")
        if not target["active"]:
            return {"gid": gid, "label": _serialize_label(target), "changed": False}
        db.deactivate_label(conn, label_id)
        row = db.find_label(conn, gid, target["author_id"], target["kind"])
    return {"gid": gid, "label": _serialize_label(row), "changed": True}
