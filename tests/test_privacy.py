"""privacy.is_safe 的单元测试。"""

from app.privacy import LabelConstraint, is_safe

# 5 人小组：年级只有 m0 是 sophomore（唯一），社团 c2 只有 m3/m4 两人
IDS = ["m0", "m1", "m2", "m3", "m4"]
GRADES = ["sophomore", "junior", "junior", "junior", "senior"]
CLUBS = ["c1", "c1", "c2", "c2", "c2"]


def _c(author_id: str, kind: str, value: str) -> LabelConstraint:
    return LabelConstraint(author_id=author_id, kind=kind, value=value)


def test_no_labels_is_safe():
    # 没有任何标注时，每位作者的点评人都有多种错排可能
    assert is_safe(IDS, GRADES, CLUBS, []) is True


def test_unique_attribute_identifies_reviewer():
    # m0 文章的点评人被标为 sophomore —— 全组只有 m0 是 sophomore，
    # 但 m0 不能评自己，于是候选为空，无解 -> 拒绝
    assert is_safe(IDS, GRADES, CLUBS, [_c("m0", "grade", "sophomore")]) is False


def test_nonexistent_attribute_value_no_solution():
    assert is_safe(IDS, GRADES, CLUBS, [_c("m1", "grade", "freshman")]) is False


def test_individually_safe_labels():
    # junior 有 m1/m2/m3 三人，任一人的文章挂「点评人是 junior」都仍有多种可能
    assert is_safe(IDS, GRADES, CLUBS, [_c("m1", "grade", "junior")]) is True
    assert is_safe(IDS, GRADES, CLUBS, [_c("m2", "grade", "junior")]) is True
    # c2 有 m2/m3/m4 三人
    assert is_safe(IDS, GRADES, CLUBS, [_c("m0", "club", "c2")]) is True


def test_two_safe_labels_jointly_identify():
    # 单条都安全；合起来后该文章点评人被夹到只剩 m1（junior ∩ c1 = {m1}）
    pair = [_c("m0", "grade", "junior"), _c("m0", "club", "c1")]
    assert is_safe(IDS, GRADES, CLUBS, pair) is False
    # 拆开各自安全
    assert is_safe(IDS, GRADES, CLUBS, [pair[0]]) is True
    assert is_safe(IDS, GRADES, CLUBS, [pair[1]]) is True


def test_two_constraints_same_author_intersect_safe():
    # 同一篇文章两条标注，候选交集 {m2,m3}：仍有两个不同点评人 -> 安全
    pair = [_c("m1", "grade", "junior"), _c("m1", "club", "c2")]
    assert is_safe(IDS, GRADES, CLUBS, pair) is True


def test_every_author_needs_two_reviewers():
    # 约束本身可满足（存在错排），但某位作者的点评人在所有错排里唯一 -> 不安全
    # m4 是唯一 senior：标注 m3 文章点评人为 senior，则只能是 m4
    assert is_safe(IDS, GRADES, CLUBS, [_c("m3", "grade", "senior")]) is False


def test_history_constraints_accumulate():
    # 历史标注（撤下的也一样传入）与新标注共同收窄
    history = [_c("m0", "club", "c2")]
    assert is_safe(IDS, GRADES, CLUBS, history) is True
    more = history + [_c("m0", "grade", "junior")]
    # c2 ∩ junior = {m2, m3}，仍两人 -> 安全
    assert is_safe(IDS, GRADES, CLUBS, more) is True
    more2 = more + [_c("m1", "grade", "senior")]
    # m1 文章 senior => 只能是 m4；再叠加前面的约束后整体不安全
    assert is_safe(IDS, GRADES, CLUBS, more2) is False
