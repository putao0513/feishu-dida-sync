---
title: feishu-dida-sync 项目说明
status: verified
updated: 2026-12-10
source: 本仓库实现与 GitHub Actions 实测
tags: [架构, 同步, 飞书, 飞书任务, 滴答清单, GitHub-Actions]
---

# feishu-dida-sync — 飞书任务 → 飞书多维表格 → 滴答清单 自动同步

> **一句话**：GitHub Actions 每小时把飞书原生任务同步到多维表格，再将有效任务同步到滴答清单，并在成功运行后按策略发送飞书私聊通知。

## 项目状态与最新进度

> **状态：已正式上线 · `verified`**。GitHub Actions 每 1 小时自动运行双阶段同步；每次运行自动滚动更新飞书 `refresh_token`，成功且符合通知策略时向本人发送飞书私聊通知。电脑关机不影响云端运行。

最近验收：Run [#47081202258](https://github.com/putao0513/feishu-dida-sync/actions/runs/47081202258)、[#47081543497](https://github.com/putao0513/feishu-dida-sync/actions/runs/47081543497)、[#47085547222](https://github.com/putao0513/feishu-dida-sync/actions/runs/47085547222)。其中最新一次扫描飞书任务 5 条并更新 5 条，阶段 1 错误 0；滴答扫描 50 条、跳过 36 条、执行 0、错误 0；refresh token 轮换成功，飞书通知 `notified: true`。

## 项目定位

| 维度 | 说明 |
|------|------|
| **数据流** | 阶段 1A：飞书原生任务 → 个人工作台「待办任务」；阶段 1B：外部项目看板（如蓝凌 BPM 看板）→ 个人工作台「待办任务」；阶段 2：个人工作台 ↔ 滴答清单（含日常待办完成反向回写） |
| **运行方式** | GitHub Actions 每小时定时执行（`cron: 0 * * * *` UTC），手动触发后强制发送成功通知 |
| **仓库地址** | `https://github.com/putao0513/feishu-dida-sync` |
| **幂等机制** | `state/task_mapping.json`（飞书任务 GUID ↔ record_id）+ `state/board_mapping.json`（外部看板记录 ↔ record_id）+ `state/mapping.json`（record_id ↔ 滴答 taskId） |

## 架构

```
飞书原生任务 ──(阶段 1A / user token)──┐
                                        ├──→ 飞书个人工作台「待办任务」──(阶段 2)──→ 滴答清单 🍵CHAGEE (→ Notion)
蓝凌项目看板 ──(阶段 1B / 只读 app)────┘
                                                       ↑
                                                 GitHub Actions
                                        每小时触发 + 自动滚动 refresh_token + 成功通知/晨报
```

### 核心组件

| 文件 | 职责 | 关键点 |
|------|------|--------|
| `core.py` | 双阶段核心引擎：飞书任务拉取、多维表格写入、滴答 API、幂等 | 所有非敏感配置已硬编码在 `_BUILTIN` |
| `sync.py` | CLI 入口：`python sync.py [--run --json --limit N --tasks-only --boards-only --dida-only --digest --source auto\|api\|cli --notify\|--notify-always]` | `--boards-only` 预演/运行外部项目看板汇聚；`--notify` 变更通知+异常告警；`--digest --run` 发送工作日晨报 |
| `feishu_oauth.py` | 飞书用户 OAuth2 授权与 `refresh_token` 滚动刷新 | `python feishu_oauth.py auth` / `refresh` / `status` |
| `oauth.py` | 滴答 OAuth2 授权、token 刷新、列清单 | `python oauth.py auth` / `status` |
| `.github/workflows/sync.yml` | GitHub Actions 每小时双阶段同步与异常告警 | 每小时 cron + 手动触发 + 自动轮换 Secret + 失败兜底告警 |
| `.github/workflows/digest.yml` | GitHub Actions 工作日 10:00 飞书私聊晨报 | `cron: 0 2 * * 1-5` UTC + 手动触发验收 |

### 已清理废弃文件（2026-12-04 已从仓库移除）

原本地服务与浏览器脚本方案（`server.py`、`index.html`、`scriptcat/`、`DEPLOY.md`）已被 GitHub Actions 云端架构完全取代并清理。

## 数据流详情

### 阶段 1：飞书原生任务 → 飞书多维表格「待办任务」

1. **拉取范围**：使用 `user_access_token` 优先调用 `/task/v2/task_v2/list_related_task`（失败时回退 `/task/v2/tasks?type=my_tasks`），拉取与我相关的全部任务（我创建 / 我负责 / 我关注），**不跳过历史已完成任务**，便于完整统计。本地未配用户令牌时可自动回退 `lark-cli task +get-related-tasks --as user`。
2. **去重与幂等**：`state/task_mapping.json` 记录 `task_guid ↔ record_id + hash`；同时兜底扫描多维表格「超链接」中的 `guid=...` 防止重复创建。
3. **字段映射与人工保护**：
   - `summary` → `任务名称`；`description` → `任务描述`；`due.timestamp` → `截止日期`；`url` → `超链接`
   - `source`：`2` → `飞书消息转任务`；`6` → `飞书文档任务`；其它值 → `飞书任务`
   - `created_at`、`completed_at`：兼容毫秒时间戳、`YYYY-MM-DD HH:MM:SS` 与 ISO8601，转换为毫秒写入 `任务创建时间`、`完成时间`；未完成任务不写完成时间
   - 任务 `creator.id` 与评论发言人通过 Contact API 解析中文姓名；仅当 `提出人or对接人` 为空时补入创建人姓名，权限或接口失败静默降级
   - 评论使用用户态 `task:comment:read` 权限读取，按创建时间正序写入 `[YYYY-MM-DD HH:mm] 姓名：评论`；评论接口失败按空评论处理；无评论时不写 `进度更新`，保护手工进度
   - **多维表格本地优先（防覆写规则）**：已有记录更新时，`任务名称`、`任务描述`、`截止日期`、`提出人or对接人`、`超链接`、`来源`、`任务创建时间`、`完成时间` 仅在多维表格为空时补齐，**绝不覆盖多维表格中人工修改过的内容**；`状态` 仅允许飞书已完成单向推进为 `已完成`（多维表格已标 `进行中` 或 `已完成` 不会被飞书未完成改回 `待办`）；`进度更新` 仅在为空或原内容为同步评论格式时更新，保护人工手写进度；`处置状态`、`优先级`、`记录类型` 仅新建写入。
4. **未配置容错**：若未配置 `FEISHU_USER_REFRESH_TOKEN` 且无本机 `lark-cli`，阶段 1 优雅跳过，不影响阶段 2。

### 多维表格统计列与视图

| 字段/视图 | 配置 | 作用 |
|---|---|---|
| `来源` (`fldsmfhu5z`) | 飞书 `source=2/6/其它` 分别映射为飞书消息转任务 / 飞书文档任务 / 飞书任务 | 任务来源统计与滴答来源标识 |
| `任务创建时间` (`fld2gHon8U`) | 对应飞书 `created_at` | 统计任务创建时间 |
| `完成时间` (`fldx5FSRg3`) | 对应飞书 `completed_at`；未完成任务留空 | 统计任务完成时间 |
| `处理耗时(天)` (`fldfvKBHAg`) | `ROUND(DAYS([完成时间],[任务创建时间]),1)`；任一时间为空时返回空 | 完成任务处理时长，单位天 |
| `任务统计` (`vewbVR1H3q`) | 表格视图，按 `来源`、`状态` 分组 | 按来源和状态查看任务数量 |
| `记录类型` (`flddxgQg9V`) | 单选：`日常待办` / `PRD 管理` / `蓝凌项目` | 单表区分日常待办、PRD 与外部协同项目 |
| `来源` (`fldsmfhu5z`) | 含 `蓝凌看板同步` 选项 | 标识外部看板汇聚来源 |
| `蓝凌项目总览` (`vewodQ07wm`) | 筛选 `记录类型=蓝凌项目` 且 `处置状态=有效`，按优先级升序 | 个人工作台内独立查看蓝凌 12 项在管项目，不污染日常待办 |
| `PRD 编号` / `PRD 阶段` / `版本` / `存疑点状态` / `进度%` | 5 个精简 PRD 字段（日常视图隐藏，`进度%` 仅对 PRD 行计算） | 承接原「PRD 管理台」核心管理能力 |

### 阶段 1B：外部项目看板（蓝凌 BPM）→ 个人工作台「待办任务」

1. **物理隔离 + 单向汇聚**：对外协同的「茶姬 & 蓝凌 BPM 项目进度看板」（`Vp3fbwwY7aJj0qsRi4kc3QVKnRc`）保持独立 Base，避免外部厂商接触个人私人工作台；云端自建应用以最小权限（`view` 只读协作者）每小时拉取一次，按 `state/board_mapping.json` 幂等汇聚到个人工作台（`记录类型=蓝凌项目`、`来源=蓝凌看板同步`）。
2. **字段与里程碑映射**：`项目/需求名称` → `任务名称`；`P0/P1` → `高优先级`、`P2` → `中优先级`、`P3` → `低优先级`；`⑩ 已验收闭环` → `已完成`、`①~③` → `待办`、`④~⑨` → `进行中`；`截止日期` 自动选取 UAT/上线/验收中最近的未过期里程碑；`任务描述` 拼装阶段、健康状态、等待方、报价人天、卡点、对接人、关联群聊与 PRD 链接。
3. **防震荡保护与未来复用**：滴答完成反向回写自动跳过 `蓝凌项目`（始终以蓝凌源看板为准）；源看板删除行时自动将个人工作台对应记录标为 `已存档` 并清理滴答任务；`_BUILTIN["project_boards"]` 为列表结构，未来接入「合同中心（甄零）」看板只需追加一项配置即可复用。
| `PRD 总览` (`vewVUyOSZS`) / `PRD 进度看板` (`vewIQzywkt`) | 筛选 `记录类型=PRD 管理` 且 `处置状态=有效`；看板按 `PRD 阶段` 分组 | 与 `任务列表`（仅看 `日常待办`）视图隔离 |

### 阶段 2：飞书多维表格 ↔ 滴答同步逻辑（含完成反向回写）

0. **滴答已完成反向回写**：阶段 2 执行前先比对滴答项目未完成列表，对已不在未完成列表中且 `GET /project/{pid}/task/{tid}` 确认 `status=2` 的已映射任务，自动回写多维表格 `状态=已完成` 及 `完成时间`（已填完成时间时不覆盖；404 已删除任务不误标完成）。
1. **读取飞书记录**：调用飞书 Base API `records/search`，按筛选条件获取
   - 读取全部记录后在本地处理：有效记录（含已完成）同步到滴答；无效记录不保留滴答任务；未再返回的已映射记录按删除处理。
2. **构建同步计划**（幂等）：
   - `hash(record_id + 字段值 + 来源 + 飞书直达链接)` 与 `state/mapping.json` 比对
   - hash 变 → `update`；未变 → `skip`；无映射 → `create`
   - **空标题记录直接跳过**，返回 `blank_skipped`
3. **执行同步**：
   - 创建：`POST /task`
   - 更新：`POST /task/{taskId}`（body 必须带 `id`），状态 `0=未完成`、`2=已完成`
   - 清理：飞书记录被删除或处置为无效时，调用 `DELETE /project/{projectId}/task/{taskId}`
4. **保存映射**：`state/mapping.json` 自动 commit + push 回仓库

### 成功通知、失败告警与工作日晨报

- **成功通知**：两阶段错误列表均为空，且有实际执行变更（含反向回写）时发送；`workflow_dispatch` 使用 `--notify-always`，无变更也发送验收消息。定时运行无变更时安静空跑，不打扰。
- **异常告警（P0 兜底）**：任一阶段报错、阻塞或抛出异常时，优先通过 `tenant_access_token` 立刻发送飞书私聊告警（不受个人 token 失效影响），并附针对性恢复命令（如滴答 401 提示 `python oauth.py auth`，飞书令牌失效提示 `python feishu_oauth.py auth`）。
- **工作日晨报（`digest.yml`）**：每个工作日北京时间 10:00 自动发送私聊简报，汇总逾期/今日到期事项、推进中 PRD 阶段与存疑卡点、日常待办统计与近 7 天平均耗时。
- 通知发送优先使用 tenant token，失败时尝试 user token；发送失败记录 `notification.notify_error`。

### 字段映射（飞书 → 滴答）

| 飞书字段 | 滴答字段 | 说明 |
|----------|----------|------|
| 任务名称 | title | 必填，空则跳过；`PRD 管理` 加 `[PRD] `、`蓝凌项目` 加 `[蓝凌] `、飞书来源日常任务加 `[飞书任务] ` 前缀 |
| 任务描述 | content | PRD 顶部拼接阶段/版本/存疑摘要；蓝凌项目正文直接透传阶段/健康状态/等待方/人天/卡点/排期/群聊与看板链接，供滴答→Notion 完整沉淀 |
| 超链接 | content 中 | PRD 附加 `PRD 文档：<url>`，蓝凌项目附加 `蓝凌项目看板：<url>`，其余附加 `飞书任务：<url>`，并附记录引用 |
| 业务方 / 记录类型 | tags | PRD 写 `PRD`、蓝凌项目写 `蓝凌项目`，并合并 `业务方` 标签 |
| 截止日期 | dueDate | `normalize_due()` 去毫秒，转 UTC |
| 任务创建时间、完成时间、进度更新 | 不同步 | 统计与评论留在多维表格，避免滴答正文冗杂 |
| 优先级 | priority | 高=5, 中=3, 低=1 |
| 状态 | status | 待办=0，已完成=2 |
| 处置状态 | 同步范围控制 | 有效记录同步；无效或源记录已删除时删除滴答任务 |
| 业务方 | （仅用于筛选） | 不写入滴答 |

## 配置

### GitHub Secrets（9 个：原有 7 个 + 飞书任务云端永动新增 2 个）

在 [仓库 Settings → Secrets → Actions](https://github.com/putao0513/feishu-dida-sync/settings/secrets/actions) 配置：

| Secret 名称 | 用途 | 获取方式 |
|------------|------|---------|
| `FEISHU_APP_ID` | 飞书应用 ID | [open.feishu.cn](https://open.feishu.cn/app) 企业自建应用（需开通 `bitable:app` 与用户权限 `task:task:read`） |
| `FEISHU_APP_SECRET` | 飞书应用密钥 | 同上 |
| `FEISHU_USER_REFRESH_TOKEN` | 飞书用户态刷新令牌（阶段 1 必需） | 本地运行 `python feishu_oauth.py auth` 后从 `config.json` 复制；后续由 Actions 自动滚动更新 |
| `GH_SECRET_PAT` | 具备本仓库 Secrets 写权限的 GitHub PAT | GitHub Settings → Personal access tokens（Fine-grained，仅授本仓 `Secrets: Read and write`），用于 Actions 自动回写 `FEISHU_USER_REFRESH_TOKEN` |
| `DIDA_CLIENT_ID` | 滴答应用 Client ID | [developer.dida365.com](https://developer.dida365.com/manage) |
| `DIDA_CLIENT_SECRET` | 滴答应用 Client Secret | 同上 |
| `DIDA_TOKEN` | 滴答 Access Token | 运行 `python oauth.py auth` 获取 |
| `DIDA_REFRESH_TOKEN` | 滴答 Refresh Token | 同上（滴答不返回，可留空） |
| `DIDA_PROJECT_ID` | 目标清单 ID | 运行 `python oauth.py projects` 查看 |

### 内置配置（`core.py` 的 `_BUILTIN`，无需配置）

飞书 Base Token、Table ID、字段映射、筛选条件、优先级映射、滴答 API 地址等非敏感配置已硬编码。

## 日常运维红线与恢复手册

- 云端接管后，日常**不要在本地运行 `python sync.py`**。飞书 `refresh_token` 每次刷新都会滚动，本地与云端并行运行可能争抢令牌并导致下一次云端授权失败。
- 手动同步或验收：打开仓库 [Actions](https://github.com/putao0513/feishu-dida-sync/actions)，选择 `Sync Feishu to Dida` → `Run workflow`。手动触发会强制发送成功验收通知，即使本次没有数据变更。
- 若 `FEISHU_USER_REFRESH_TOKEN` 失效：在已安装依赖的本机终端运行 `python feishu_oauth.py auth` 完成飞书用户授权；随后运行 `gh secret set FEISHU_USER_REFRESH_TOKEN -R putao0513/feishu-dida-sync`，按提示粘贴新 token。命令通常约 1 分钟完成。只把值写入 GitHub Secret，不粘贴到聊天、文档或命令参数中。
- 恢复后到 Actions 手动 `Run workflow`，确认运行成功、token 自动轮换以及飞书私聊通知结果。

## 本地开发

```bash
# 1. 语法检查
python -m py_compile core.py sync.py oauth.py feishu_oauth.py

# 2. 预演阶段 1（仅生成多维表格写入计划，不写入线上）
python sync.py --tasks-only

# 3. 预览双阶段同步计划（不写入）
python sync.py

# 4. 执行同步（真实写入滴答）
python sync.py --run

# 5. 查看滴答凭据状态
python oauth.py status

# 6. 重新授权滴答（token 过期时）
python oauth.py auth

# 7. 查看滴答清单列表
python oauth.py projects
```

## 本地 config.json（开发用）

本地开发可用 `config.json` 覆盖 `_BUILTIN`，优先级：环境变量 > config.json > _BUILTIN。

**`config.json` 不入库**（`.gitignore` 排除），生产环境全靠 GitHub Secrets。

## 排障速查

| 症状 | 原因 | 解决 |
|------|------|------|
| `FEISHU_APP_ID / FEISHU_APP_SECRET 环境变量未设置` | GitHub Secrets 未配 | 配置 2 个飞书凭据 |
| `飞书认证失败` | App ID/Secret 错误或应用未发布 | 检查飞书后台，发布应用版本 |
| `飞书 API xxx: xxx` | 权限不足或表格未授权 | 飞书应用加 `bitable:app` 权限 + 添加为表格协作者 |
| `dida.token 已过期` | 滴答 token 失效 | 本地跑 `python oauth.py auth`，更新 Secret |
| `Invalid header value` | token 含换行/空格 | 确认 Secret 值无尾部空白（代码已加 `.strip()`） |
| `403 Forbidden`（滴答 OAuth） | WAF 拦截 `127.0.0.1` | redirect_uri 必须用 `http://localhost:38000/callback` |
| `invalid_client`（滴答 OAuth） | 端点用错 | 必须用 `dida365.com`（非 `ticktick.com`） |
| `Permission denied to github-actions[bot]` | 工作流无写权限 | 确认 workflow 有 `permissions: contents: write` |

## 关键技术细节

### 滴答 OAuth 注意事项
- 授权端点：`https://dida365.com/oauth/authorize`（国内版）
- Redirect URL：**必须用 `localhost`**，WAF 拦截 `127.0.0.1`
- 不返回 `refresh_token`，token 过期需手动重新授权
- 开发者后台需登记 Redirect URL 与 config 逐字符一致

### 飞书 API 字段格式
- 文本字段返回 `[{type:"text", text:"内容"}]` 列表 → `_normalize_field()` 归一化为字符串
- 多选字段返回 `["选项1", "选项2"]` 数组（保留原格式）
- URL 字段返回 `{text:"显示文字", link:"https://..."}` → 归一化为 text

### 幂等同步
- `state/mapping.json` 由 GitHub Actions 自动 commit 回仓库（`[skip ci]` 防循环）
- hash 算法：`md5(title + content + due + priority + status + disposition)`
- 飞书“已完成”状态同步为滴答 `status=2`；恢复待办同步为 `status=0`
- 飞书记录被物理删除或处置状态改为无效时，删除其映射的滴答任务；需确保飞书完整分页读取成功后才执行清理

## 验证状态

| 项目 | 状态 | 证据 |
|------|------|------|
| GitHub Actions 定时同步 | ✅ verified | 2026-11-19 手动触发成功，12 条同步 0 错误 |
| 飞书完成状态同步 | ✅ verified | Run #47081202258 / #47081543497：云端状态映射成功 |
| 源记录失效/删除清理 | ⏳ candidate | 已实现滴答删除计划，待完整扫描与真实删除验证 |
| 飞书 API 直连读取 | ✅ verified | 12 条记录扫描正常 |
| 滴答 API 创建/更新任务 | ✅ verified | 12 条全部 update 成功 |
| mapping.json 自动提交 | ✅ verified | `[skip ci]` commit 已推送 |
| OAuth 授权流程 | ✅ verified | 真实授权页跑通（localhost redirect） |
| 飞书原生任务 → 多维表格同步 | ✅ verified | Run #47085547222：source_mode=list_related_task，扫描 5，update 5，errors 0 |
| 来源、创建/完成时间与评论字段同步 | ✅ verified | Run #47085547222：阶段 1 扫描 5 条，update 5，errors 0 |
| 滴答飞书来源前缀与直达链接 | ⏳ candidate | 本次阶段 2 无变更（executed 0），需验证实际字段更新 |
| 飞书原生任务云端定时同步 + Secret 自动轮换 | ✅ verified | Runs #47081202258 / #47081543497；本次 #47085547222 轮换成功 |
| 每小时定时触发 | ✅ verified | workflow cron 为每小时；Runs #47081202258 / #47081543497 success |
| 双轮幂等验收 | ✅ verified | Runs #47081202258 / #47081543497：连续云端运行验证自动轮换与幂等 |
| 飞书同步成功私聊通知 | ✅ verified | Run #47085547222：notified: true，tenant token 通道；无变更定时空跑不通知，`workflow_dispatch` 强制通知 |
| Run #47081202258 | ✅ verified | 双阶段云端真实同步成功；状态映射成功并完成飞书 refresh token 自动轮换 |
| Run #47081543497 | ✅ verified | 新 refresh token 再次可用；连续运行幂等，无重复写入 |
| Run #47085547222 | ✅ verified | 飞书任务扫描 5、更新 5、错误 0；滴答扫描 50、跳过 36、执行 0、错误 0；token 轮换成功；`notified: true`；完成记录公式样本 21 天 |
