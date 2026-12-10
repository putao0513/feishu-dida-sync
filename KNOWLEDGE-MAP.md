---

title: feishu-dida-sync 知识索引

status: candidate

updated: 2026-12-10

source: 本仓库实现与 GitHub Actions 实测记录

tags: [索引, 知识图谱, 跨agent共享]

---



# KNOWLEDGE-MAP.md — 先读这里再找文件



任何 agent 改完东西，必须**追加**登记到下方「关键结论索引」与「变更记录」（规则见 `AGENTS.md`）。

状态：`verified` = 真实接口/页面跑通；`candidate` = 未实测；`outdated` = 已过期。



## 快速检索



| 意图 | 入口 |

|---|---|

| 协作规则 / 三同步 | `AGENTS.md`（Claude Code 看 `CLAUDE.md`） |

| 架构、配置、排障、验证 | `README.md` |

| 改同步逻辑 / 字段映射 / 幂等 | `core.py` → `sync.py` |

| 改飞书 API 调用 | `core.py` → `_feishu_token()` / `_feishu_api()` / `_normalize_field()` |

| 改滴答 API 调用 | `core.py` → `dida_request()` / `build_task()` |

| 改 GitHub Actions 工作流 | `.github/workflows/sync.yml` |

| 飞书用户 OAuth 授权与 refresh_token 刷新 | `feishu_oauth.py` |

| 授权、换 token、列清单（滴答） | `oauth.py` |

| 部署指南（历史） | `DEPLOY.md`（部分已过时，架构已转 GitHub Actions） |

| 查历史排障结论 | 下方「关键结论索引」、工作区 `.workbuddy/memory/*.md` |



## 文件清单



| 路径 | 职责 | 状态 | 证据 |

|---|---|---|---|

| `AGENTS.md` | 跨 agent 三同步铁律与验证清单 | verified | 用户 2026-11-18 要求并落地 |

| `CLAUDE.md` | Claude Code 入口，指向 AGENTS.md | verified | 新建 |

| `README.md` | 项目架构、配置、双阶段流程与运行验证 | verified | 2026-12-03 补齐上线状态、字段映射、运维恢复与三次 Actions 验收记录 |

| `KNOWLEDGE-MAP.md` | 本索引 | candidate | 2026-12-03 更新 |

| `core.py` | 双阶段同步、评论/姓名解析、统计字段、滴答 API 与通知 | verified | 2026-12-03 新增公式统计/私聊通知，Run #47085547222 success，含私聊通知成功 |

| `sync.py` | CLI 双阶段入口与成功通知触发参数 | verified | 2026-12-03 新增 --notify / --notify-always |

| `feishu_oauth.py` | 飞书用户 OAuth2 授权与 refresh_token 滚动刷新 | verified | 2026-12-03 默认授权 scope 包含 task:comment:read |

| `oauth.py` | 滴答 OAuth2 授权、刷新、列清单 | verified | 真实授权页跑通（localhost redirect） |

| `.github/workflows/sync.yml` | 每小时双阶段同步、滴答完成回写、Secret 轮换与异常告警 | verified | 2026-12-04 增加异常兜底告警 |
| `.github/workflows/digest.yml` | 工作日 10:00 飞书私聊晨报（逾期/PRD进展/周统计） | verified | 2026-12-04 调整为工作日 10:00，Run #47253941617 实测通过 |

| `config.example.json` | 入库模板（空凭据） | verified | 保留参考 |

| `config.json` | 本地开发配置 | verified | 不入库，生产全靠 Secrets |

| `server.py` | **已废弃**：本地 HTTP 服务 | outdated | 被 GitHub Actions 取代 |

| `index.html` | **已废弃**：本地控制台 | outdated | 同上 |

| `scriptcat/` | **已废弃**：浏览器脚本 | outdated | 网站禁用右键，方案失效 |

| `DEPLOY.md` | 历史部署指南 | outdated | 架构已转 GitHub Actions |



## 关键结论索引（append-only）



| 日期 | 问题 / 坑 | 结论 | 证据 | 状态 |

|---|---|---|---|---|

| 11-17 | `lark-cli base +record-list --format ndjson` 的 stdout | 是 manifest，不是 `{"ok":true,...}` 包装；临时文件用 `finally` 回收 | 实测 | verified |

| 11-17 | 飞书 datetime 带毫秒 `.000+08:00` | `normalize_due()` 去毫秒；滴答按 UTC 存 | 真实创建并读回 | verified |

| 11-17 | 飞书单选字段 | 写入用数组（如 `["中优先级"]`） | `+field-list` | verified |

| 11-17 | OAuth 报 `redirect_uri must be registered` | 开发者中心登记的 URL 与 config 逐字符一致 | 用户实报 + 修复 | verified |

| 11-17 | 官方未返回 `refresh_token` | 401 时提示重跑 `python oauth.py auth` | 真实授权响应 | verified |

| 11-17 | 幂等 | `mapping.json` 存 record_id ↔ taskId + hash；复跑 skip 全量 | 真实 LIVE + 复跑 | verified |

| 11-18 | 滴答更新任务 `POST /task/{taskId}` | body 的 `id` 与 `projectId` **均必填** | 官方文档 + 真实 POST | verified |

| 11-18 | 滴答国内版删除端点 | `DELETE /open/v1/project/{pid}/task/{tid}` → 200 | 真实探查 | verified |

| 11-18 | 滴答接口慢响应 | 偶发 30.6s；超时改 60s；不加自动重试防重复建任务 | 真实计时 | verified |

| 11-18 | 空标题记录 | 直接跳过返回 `blank_skipped`，不生成 `(untitled)` | 三方对账 | verified |

| 11-18 | 跨站写接口 | Origin 白名单回显，其它来源 403 | 真实预检 | verified |

| 11-18 | 三同步规则 | 任何 agent 改动必须同提交更新内容 / README / 索引 | 用户要求 | verified |

| 11-19 | `lark-cli not found in PATH`（GitHub Actions） | 改用飞书 HTTP API 直连（`_feishu_api()`），需 `FEISHU_APP_ID/SECRET` | Actions 日志 | verified |

| 11-19 | 飞书 API 文本字段格式 | 返回 `[{type:"text",text:"..."}]` 列表，需 `_normalize_field()` 归一化 | Actions 日志 | verified |

| 11-19 | 滴答 token 含换行符致 `Invalid header value` | `cfg()` 环境变量读取加 `.strip()` | Actions 日志 | verified |

| 11-19 | 滴答 OAuth 403 Forbidden | WAF 拦截 `127.0.0.1`，redirect_uri 改用 `http://localhost:38000/callback` | curl 逐端点测试 | verified |

| 11-19 | 滴答 OAuth `invalid_client`（ticktick.com） | 应用注册在 dida365.com，端点必须用 `dida365.com` | 真实授权页 | verified |

| 11-19 | `Permission denied to github-actions[bot]` | workflow 加 `permissions: contents: write` | Actions 日志 | verified |

| 11-19 | GitHub Actions 首次同步 | 12 条飞书记录 → 12 条滴答更新，0 错误，mapping 自动 commit | Actions 日志 | verified |

| 11-26 | 完成状态与源记录删除 | 读取全部飞书记录；有效项状态映射为滴答 `status=0/2`；无效或源记录缺失时删除映射任务 | 代码实现；需 Actions 实测 | candidate |

| 12-03 | 飞书原生任务读取接口与用户态鉴权 | `lark-cli task +get-related-tasks --dry-run` 底层为 `/task/v2/task_v2/list_related_task`（覆盖创建/负责/关注，含历史已完成）；读取个人任务必须用 `user_access_token`，云端靠 `FEISHU_USER_REFRESH_TOKEN` + `GH_SECRET_PAT` 每次运行滚动回写 Secret 实现永动 | `lark-cli` 实测拉取 3 条 + 本地两阶段 DRY-RUN 通过 | verified |



| 12-03 | 阶段 1 本地只读预演 | `python sync.py --tasks-only` 拉取 3 条（含 1 条历史已完成），生成 3 条 create 计划且 `executed: 0`；云端 Secret 轮换与真实写入仍为 candidate | 本地 DRY-RUN 输出 | verified |



| 12-03 | 统计公式与统计视图 | 处理耗时(天) 使用 ROUND(DAYS([完成时间],[任务创建时间]),1)；任务统计按来源和状态分组 | 字段读回及 27 条已完成记录抽样：有完整时间的样本计算为 21 天 | verified |
| 12-10 | 单入口极简瘦身 + 全表去除 `[feishu]` 尾行 | 短期单人使用回归个人工作台唯一数据入口（原独立蓝凌看板 `Vp3fbwwY7aJj0qsRi4kc3QVKnRc` 改名归档、停用跨表覆写）；个人工作台 11 视图精简为 4 视图（`1. 日常待办`/`2. 项目推进`/`3. PRD 推进`/`4. 归档与历史`）；全表移除滴答末尾冗余 `[feishu]` 引用并升级 `_hash` (`v2_no_feishu_ref`) 一次洗净滴答历史正文；12 条蓝凌项目保留 `[蓝凌]` 前缀/标签、晨报播报与滴答完成反向回写 | Actions Run #48495987904 实测全绿（提交 `744c7595`）：阶段1 `skip=8, errors=0`，阶段2 全量清洗 `update=56, errors=0`，`notified=true` | verified |
## 变更记录（append-only）



| 日期 | 提交 | 内容 | 框架 | 索引 |

|---|---|---|---|---|

| 11-17 | `39e684f`…`f35e67b` | 仓库基线、日期归一化、OAuth 兜底、授权成功 + 全量 LIVE | （当时无 README） | （当时无索引） |

| 11-18 | `d87b826` | 更新补 `id`、空标题过滤、CORS 白名单、超时 60s、控制台文案 | 补建 `README.md` | 补建本文件 |

| 11-18 | 一次 | 新增 `AGENTS.md`、`CLAUDE.md` 落地三同步铁律 | `README.md` 同步 | 本文件同步 |

| 11-19 | 多次 | **架构迁移**：lark-cli→飞书 HTTP API、本地服务→GitHub Actions、OAuth 403/invalid_client 修复、token strip | **全面重写** | **本次更新** |

| 2026-11-26 | 本次 | 增加完成状态同步；删除飞书中已删除或无效记录对应的滴答任务 | `core.py`、`README.md` | 本次更新 |

| 2026-12-03 | 本次 | 新增阶段 1「飞书原生任务（含历史已完成）→ 多维表格」同步、`feishu_oauth.py` 与 Actions 自动滚动更新 `FEISHU_USER_REFRESH_TOKEN` | `core.py`、`sync.py`、`feishu_oauth.py`、`sync.yml`、`README.md` | 本次更新 |

| 2026-12-03 | 本次 | README 补充双阶段本地命令与验证边界；索引追加 DRY-RUN 证据 | README.md | 本次更新 |


| 2026-12-03 | 本次 | 新增姓名解析与通知，设置每小时同步，并创建处理耗时公式列及分组统计视图 | core.py、sync.py、sync.yml、README.md | 本次更新 |

| 2026-12-03 | Codex | 完整补齐 README 最新上线状态、字段映射、运维恢复手册与三次 Actions 验收记录 | `README.md` | 本次更新 |
| 2026-12-04 | Antigravity | 合并原「PRD 管理台」至主表，新增 `记录类型` 与 5 个精简 PRD 字段及视图；`core.py` 适配 `记录类型` 默认值与 `[PRD] ` 滴答前缀 | `core.py`、`README.md` | 本次更新 |
| 2026-12-04 | Antigravity | 落地 5 项系统优化：失败私聊告警、滴答已完成反向回写、PRD 摘要/标签透传、多维表格 PRD 阶段自动联动、工作日早 9 点晨报及清理废弃文件 | `core.py`、`sync.py`、`sync.yml`、`digest.yml`、`README.md` | 本次更新 |
| 2026-12-04 | Antigravity | 提高多维表格本地优先级：阶段 1 更新模式改为仅空值补齐与单向完成推进，绝不覆盖人工改过的标题/描述/截止日期/状态/手工进度 | `core.py`、`README.md` | 本次更新 |
| 2026-12-10 | Antigravity | 补齐双主线「合同中心项目」记录类型/滴答前缀与收集表（`vewMqJldjg`），配套 `personal-workbench` 统一录入与群聊锚点联动 | `core.py`、`README.md` | 本次更新 |
| 2026-12-10 | Antigravity | 将「快捷笔记」合并入主表实现真正 1 Base · 1 表：新增 `[笔记] ` 滴答前缀/标签同步进 Notion、晨报自动排除快捷笔记 | `core.py`、`README.md` | 本次更新 |
| 2026-12-10 | Antigravity | 拆分 `2. 蓝凌专用` / `3. 合同中心专用` 双系统视图，新增 `_infer_business_tags()` 自动识别飞书任务业务方（空值补齐不覆写人工），并归档 4 条重叠旧待办、给收集表补加业务方选项 | `core.py`、`README.md` | 本次更新 |
