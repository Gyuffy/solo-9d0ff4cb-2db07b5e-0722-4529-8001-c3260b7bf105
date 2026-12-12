# 互评公示 API

写作社匿名互评的公示服务。每组 4～9 人，每人写一篇、点评别人的一篇，
每篇文章恰有一条评语。编辑可以给某条评语挂上「点评人的年级 / 社团」
标注；服务在每次添加标注时做去匿名化判定，只有通过判定的标注才会公示。

## 判定模型

每位作者都知道三件事：名册（含所有人的年级、社团）、互评规则
（每人评且仅评一篇别人的文章，即 reviewer → author 的一个错排）、
以及自己点评了谁。

给定**所有公开过的标注**（含曾经挂出后撤下的），一条标注集合可以发布，
当且仅当：

> 对每一位作者，都能找出至少两种与标注相容的完整分工，
> 且这两种分工里点评该作者文章的人**不同**。

等价表述：在所有相容错排中，每位作者的点评人至少有两个不同的可能人选。
实现见 `app/privacy.py`，对 n ≤ 9 直接回溯枚举全部错排并剪枝。

### 关键语义

- **撤下不等于没公开过**：撤下的标注保留在历史中，继续参与之后的判定；
  历史落盘在 SQLite，服务重启后依然有效。
- **被拒绝的标注从未公开**：提交即未通过判定的标注会被硬删除，不进历史。
- **批量提交逐条判定**：按提交顺序贪心接受，任一标注会破坏判定就拒绝它，
  此前已接受的不受影响。因此「两条单独可发、合发会暴露身份」时，
  同时提交只会挂出先通过的一条。
- **公示不暴露实际分工**：公示接口只返回作者、评语和当前挂出的标注；
  实际点评人信息只在编辑接口返回。
- 标注取值默认由服务端按实际点评人的年级/社团自动补全；
  显式传值且与事实不符时返回 `400`。

## 启动

### Docker Compose

```bash
docker compose up --build -d
# 打开 http://localhost:8000/docs 查看交互式文档
curl http://localhost:8000/health
```

数据保存在命名卷 `review-data`（容器内 `/data/reviews.db`），
`docker compose down` 不会删除；`docker compose down -v` 才会清空。

### 本地运行

```bash
pip install -r requirements.txt
REVIEW_DB_PATH=./reviews.db uvicorn app.main:app --reload
```

## 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/groups` | 录入名册、实际分工与评语，创建小组 |
| `GET` | `/groups` | 小组列表 |
| `GET` | `/groups/{gid}/publication` | **公示视图**：作者、评语、当前标注 |
| `GET` | `/groups/{gid}` | 编辑视图：名册、实际分工、全部标注（含撤下历史） |
| `GET` | `/groups/{gid}/labels` | 标注历史（撤下的标注 `active=false`） |
| `POST` | `/groups/{gid}/labels` | 添加一条或一批标注，逐条判定 |
| `DELETE` | `/groups/{gid}/labels/{label_id}` | 撤下标注（仍计入公开历史） |

### 创建小组

```bash
curl -X POST http://localhost:8000/groups -H 'Content-Type: application/json' -d '{
  "name": "写作社第一组",
  "members": [
    {"member_id": "m0", "name": "甲", "grade": "sophomore", "club": "c1"},
    {"member_id": "m1", "name": "乙", "grade": "junior",    "club": "c1"},
    {"member_id": "m2", "name": "丙", "grade": "junior",    "club": "c2"},
    {"member_id": "m3", "name": "丁", "grade": "junior",    "club": "c2"},
    {"member_id": "m4", "name": "戊", "grade": "senior",    "club": "c2"}
  ],
  "assignments": [
    {"reviewer_id": "m0", "author_id": "m1", "comment": "..."},
    {"reviewer_id": "m1", "author_id": "m2", "comment": "..."},
    {"reviewer_id": "m2", "author_id": "m3", "comment": "..."},
    {"reviewer_id": "m3", "author_id": "m4", "comment": "..."},
    {"reviewer_id": "m4", "author_id": "m0", "comment": "..."}
  ]
}'
```

校验规则：人数 4～9；`member_id` 唯一；分工必须是覆盖全体成员的错排
（不能自评、每人恰好评一篇、每篇恰有一评）。

### 添加标注（单条 / 批量同构）

```bash
curl -X POST http://localhost:8000/groups/$GID/labels \
  -H 'Content-Type: application/json' -d '{
  "labels": [
    {"author_id": "m2", "kind": "grade"},
    {"author_id": "m2", "kind": "club"}
  ]
}'
```

响应：

```json
{
  "gid": "...",
  "accepted": [ {"id": 7, "author_id": "m2", "kind": "grade", "value": "junior", "active": true, ...} ],
  "rejected": [ {"author_id": "m2", "kind": "club", "value": "c1", "reason": "would_identity_reviewer"} ],
  "accepted_count": 1,
  "rejected_count": 1
}
```

- `kind` 仅支持 `"grade"`（年级）与 `"club"`（社团）；
- 不传 `value` 时按实际点评人的属性自动取值；
- `reason=would_identity_reviewer` 表示该标注会让某位作者的点评人唯一，
  公示保持不变。

### 撤下标注

```bash
curl -X DELETE http://localhost:8000/groups/$GID/labels/7
```

撤下后公示不再显示，但标注仍以 `active=false` 留在历史中并继续参与判定。

## 测试

```bash
pip install -r requirements.txt httpx pytest
python -m pytest tests/ -q
```

覆盖：判定算法的 8 个场景（无标注、唯一属性、交集收窄、历史累积等）
与 API 的 14 个端到端场景（建组校验、自动取值、错误值 400、拒绝后公示不变、
批量只发一项、撤下仍约束、重新挂出、重启持久化）。

## 目录结构

```
app/
  main.py      # FastAPI 路由与请求模型
  privacy.py   # 错排穷举与发布判定
  db.py        # SQLite 持久化
tests/
  test_privacy.py
  test_api.py
Dockerfile
docker-compose.yml
requirements.txt
```
