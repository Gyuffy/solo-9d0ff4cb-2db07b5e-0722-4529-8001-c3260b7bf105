"""API 端到端测试：建组、公示、标注增删、批量判定与持久化。

名册（与 test_privacy 一致）：
    m0 sophomore/c1, m1 junior/c1, m2 junior/c2, m3 junior/c2, m4 senior/c2
分工（reviewer -> author）：
    m0->m1, m1->m2, m2->m3, m3->m4, m4->m0
因此各文章的实际点评人：
    m0<-m4(senior/c2), m1<-m0(sophomore/c1), m2<-m1(junior/c1),
    m3<-m2(junior/c2), m4<-m3(junior/c2)
标注值默认不传，由服务端按实际点评人补全。
"""

import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "reviews.db"
    monkeypatch.setenv("REVIEW_DB_PATH", str(db_file))
    from app import db as db_module
    from app.main import app

    monkeypatch.setattr(db_module, "DB_PATH", str(db_file))
    db_module.init_db()
    with TestClient(app) as c:
        yield c


def _payload():
    members = [
        {"member_id": "m0", "name": "甲", "grade": "sophomore", "club": "c1"},
        {"member_id": "m1", "name": "乙", "grade": "junior", "club": "c1"},
        {"member_id": "m2", "name": "丙", "grade": "junior", "club": "c2"},
        {"member_id": "m3", "name": "丁", "grade": "junior", "club": "c2"},
        {"member_id": "m4", "name": "戊", "grade": "senior", "club": "c2"},
    ]
    cycle = {"m0": "m1", "m1": "m2", "m2": "m3", "m3": "m4", "m4": "m0"}
    assignments = [
        {"reviewer_id": r, "author_id": a, "comment": f"评语给{a}"}
        for r, a in cycle.items()
    ]
    return {"name": "写作社第一组", "members": members, "assignments": assignments}


def _create(client) -> str:
    r = client.post("/groups", json=_payload())
    assert r.status_code == 201, r.text
    return r.json()["gid"]


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_create_group_and_publication_shape(client):
    gid = _create(client)
    r = client.get(f"/groups/{gid}/publication")
    assert r.status_code == 200
    entries = r.json()["entries"]
    assert len(entries) == 5
    assert {e["author_id"] for e in entries} == {"m0", "m1", "m2", "m3", "m4"}
    assert "reviewer" not in r.text  # 公示不暴露实际分工
    assert all(e["labels"] == [] for e in entries)
    assert entries[0]["comment"]


def test_reject_invalid_group_self_review(client):
    payload = _payload()
    payload["assignments"][0]["reviewer_id"] = payload["assignments"][0]["author_id"]
    assert client.post("/groups", json=payload).status_code == 422


def test_reject_invalid_group_size(client):
    payload = _payload()
    payload["members"].pop()
    assert client.post("/groups", json=payload).status_code == 422


def test_reject_when_coverage_incomplete(client):
    payload = _payload()
    payload["assignments"][0]["reviewer_id"] = "m1"  # 制造重复点评人
    assert client.post("/groups", json=payload).status_code == 422


def test_add_safe_label_appears_in_publication(client):
    gid = _create(client)
    # m1 的实际点评人 m0 是 sophomore，全组唯一但不能评自己 -> 该标注无解，
    # 换成 m2（实际点评人 m1：junior/c1，junior 有三人）
    r = client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "grade"}]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["accepted_count"] == 1
    assert r.json()["accepted"][0]["value"] == "junior"
    pub = client.get(f"/groups/{gid}/publication").json()["entries"]
    e2 = next(e for e in pub if e["author_id"] == "m2")
    assert len(e2["labels"]) == 1
    assert e2["labels"][0]["kind"] == "grade"


def test_value_auto_derived_from_actual_reviewer(client):
    gid = _create(client)
    # m1 的实际点评人是 m0（sophomore / c1），不传 value 由服务端补全
    r = client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m1", "kind": "club"}]},
    )
    assert r.status_code == 200
    assert r.json()["accepted_count"] == 1
    assert r.json()["accepted"][0]["value"] == "c1"
    # 年级 sophomore 全组唯一且 m0 不能自评 -> 无解，拒绝
    r2 = client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m1", "kind": "grade"}]},
    )
    assert r2.json()["rejected_count"] == 1


def test_wrong_explicit_value_rejected_400(client):
    gid = _create(client)
    # m2 实际点评人 m1 是 junior/c1，谎报 senior 与事实不符
    r = client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "grade", "value": "senior"}]},
    )
    assert r.status_code == 400


def test_unsafe_label_rejected_and_publication_unchanged(client):
    gid = _create(client)
    # m2 实际点评人 m1（junior/c1）。先挂安全的 grade=junior，
    # 再挂 club=c1：junior∩c1 = {m1} 唯一 -> 拒绝，公示不变
    first = client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "grade"}]},
    )
    assert first.json()["accepted_count"] == 1
    second = client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "club"}]},
    )
    body = second.json()
    assert body["accepted_count"] == 0
    assert body["rejected_count"] == 1
    assert body["rejected"][0]["reason"] == "would_identity_reviewer"
    pub = client.get(f"/groups/{gid}/publication").json()["entries"]
    e2 = next(e for e in pub if e["author_id"] == "m2")
    assert len(e2["labels"]) == 1  # 仍是第一条
    # 被拒绝的标注从未公开，历史里只有一条
    history = client.get(f"/groups/{gid}/labels").json()["labels"]
    assert len(history) == 1


def test_batch_publishes_only_one_when_pair_identifies(client):
    gid = _create(client)
    # 两条都是 m2 的属性：grade 单独安全；grade+club 交集唯一
    r = client.post(
        f"/groups/{gid}/labels",
        json={
            "labels": [
                {"author_id": "m2", "kind": "grade"},
                {"author_id": "m2", "kind": "club"},
            ]
        },
    )
    body = r.json()
    assert body["accepted_count"] == 1
    assert body["rejected_count"] == 1
    assert body["accepted"][0]["kind"] == "grade"


def test_removed_label_still_counts_and_blocks_new_one(client):
    gid = _create(client)
    client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "grade"}]},
    )
    label_id = client.get(f"/groups/{gid}/labels").json()["labels"][0]["id"]
    d = client.delete(f"/groups/{gid}/labels/{label_id}")
    assert d.status_code == 200 and d.json()["changed"] is True
    # 公示已无标注
    pub = client.get(f"/groups/{gid}/publication").json()["entries"]
    assert all(not e["labels"] for e in pub)
    # 撤下仍算公开过：club 与历史 grade 交集唯一，依旧拒绝
    r = client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "club"}]},
    )
    assert r.json()["rejected_count"] == 1
    history = client.get(f"/groups/{gid}/labels").json()["labels"]
    assert len(history) == 1
    assert history[0]["active"] is False
    assert history[0]["removed_at"]


def test_reactivate_historical_label(client):
    gid = _create(client)
    client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "grade"}]},
    )
    label_id = client.get(f"/groups/{gid}/labels").json()["labels"][0]["id"]
    client.delete(f"/groups/{gid}/labels/{label_id}")
    r = client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "grade"}]},
    )
    assert r.json()["accepted_count"] == 1
    history = client.get(f"/groups/{gid}/labels").json()["labels"]
    assert len(history) == 1 and history[0]["active"] is True


def test_delete_unknown_label_404(client):
    gid = _create(client)
    assert client.delete(f"/groups/{gid}/labels/9999").status_code == 404


def test_persistence_across_restart(client, tmp_path, monkeypatch):
    gid = _create(client)
    client.post(
        f"/groups/{gid}/labels",
        json={"labels": [{"author_id": "m2", "kind": "grade"}]},
    )
    label_id = client.get(f"/groups/{gid}/labels").json()["labels"][0]["id"]
    client.delete(f"/groups/{gid}/labels/{label_id}")

    # 模拟重启：重新加载模块并重新打开同一个数据库文件
    from app import db as db_module
    importlib.reload(db_module)
    db_module.init_db()
    from app import main as main_module
    importlib.reload(main_module)
    with TestClient(main_module.app) as client2:
        history = client2.get(f"/groups/{gid}/labels").json()["labels"]
        assert len(history) == 1
        assert history[0]["active"] is False
        # 重启后历史约束依然生效
        r = client2.post(
            f"/groups/{gid}/labels",
            json={"labels": [{"author_id": "m2", "kind": "club"}]},
        )
        assert r.json()["rejected_count"] == 1
        pub = client2.get(f"/groups/{gid}/publication").json()
        assert len(pub["entries"]) == 5
