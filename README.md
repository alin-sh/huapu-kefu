# 华谱科仪官方智能客服

基于 **LangGraph + LangChain + RAG** 的官网级智能客服系统，支持多人并发访问、SSE 流式输出、来源溯源与八大应用领域内容展示。

---

## 一、能力概览

| 能力 | 实现 |
|---|---|
| 意图路由 | 规则路由（零网络开销）+ 可选 LLM 路由（`USE_LLM_ROUTER=1`） |
| 知识检索 | 官网全站 268 页 → 622 分片，智谱 `embedding-3`（2048 维）向量检索 + BM25 + RRF 融合 |
| 工作流 | LangGraph `StateGraph`：classify → retrieve/reject → respond → validate → trim |
| 会话管理 | LangGraph checkpointer（**MySQL 持久化**，重启不失忆、多 worker 共享；不可用时自动退回 SQLite） |
| 会话留痕 | **每一个会话及其全部提问/回复都写入 MySQL**（`chat_sessions` + `chat_messages`），支持管理端检索与 CSV 导出 |
| 登录注册 | **手机号 + 短信验证码**登录/注册，用户、验证码、登录态全部落库；未登录禁止咨询 |
| 流式输出 | SSE 逐字推送，首字延迟约 2~4 秒，吐字 130~180 字/秒 |
| 并发控制 | 信号量限流（8 并发）+ 每 IP 限速（30 次/分）+ 单请求 150 秒超时 |
| 内容展示 | 视频中心（41 条全有封面）+ 应用文献 + 八大应用领域（75 条真实方案） |
| 多语言 | 9 种语言界面（简/繁/英/日/韩/西/法/德/俄） |
| 安全 | 订单双要素校验、CORS 白名单、验证码只存哈希且一次性、提示注入拦截、竞品与隐私话题拒答 |

---

## 二、快速启动

> 环境要求：**Python 3.12+**（3.12 / 3.13 均可）。Node.js 仅在跑前端自动化测试时需要，正常使用**不需要**装 Node。
> 仓库已内置预构建好的 RAG 索引（`kb/data/knowledge_base.json`、`rag_chunks.json`、`rag_vectors.npy`），**克隆后无需重建索引**，只需填一个智谱 API Key 即可对话。
> MySQL 为可选项：`.env.example` 默认 `MYSQL_ENABLED=0`，会话自动落本地 SQLite，零额外依赖即可跑起来。此时登录账号 / 验证码等认证数据降级为内存模式（重启后重新登录即可），需要持久化账号再启用 MySQL。

### 1. 拉取代码并创建虚拟环境

```bash
git clone https://github.com/alin-sh/huapu-kefu.git
cd huapu-kefu

# Windows
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .

# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

（依赖清单见 `pyproject.toml`；国内网络慢可加 `-i https://pypi.tuna.tsinghua.edu.cn/simple`。）

### 2. 配置密钥（必做）

```bash
# Windows
copy .env.example .env
# macOS / Linux
cp .env.example .env
```

打开 `.env`，**只需改一处**：

```ini
ZHIPU_API_KEY=你的智谱 API Key    # 申请地址 https://open.bigmodel.cn/ → API Keys
```

其余配置保持默认即可运行。可选说明：

| 变量 | 默认 | 说明 |
|---|---|---|
| `ZHIPU_BASE_URL` | 智谱官方地址 | 兼容 OpenAI 协议的其他网关可改这里 |
| `MYSQL_ENABLED` | `0` | 改为 `1` 并填好连接信息即启用 MySQL 会话库（见第三节） |
| `AUTH_REQUIRED` | `1` | 登录后才能咨询；`SMS_PROVIDER=console` 时验证码会打印在服务端日志与 `logs/sms.log`，方便本地自测 |
| `ADMIN_TOKEN` | 空 | 管理端查询会话记录的令牌，对外部署时请改成随机字符串 |
| `BUILTIN_ACCOUNTS` | 空 | 过渡用的账号密码登录，格式 `账号:密码:显示名[:角色]`，不填则不启用 |

### 3. 启动服务

```bash
# Windows 一键启动（自动建虚拟环境、装依赖、补 .env）
启动客服系统.bat

# 或手动启动
.venv\Scripts\python.exe -m uvicorn server:app --host 0.0.0.0 --port 8766

# 开发模式（改代码自动重载）
.venv\Scripts\python.exe -m uvicorn server:app --host 0.0.0.0 --port 8766 --reload

# macOS / Linux
.venv/bin/python -m uvicorn server:app --host 0.0.0.0 --port 8766
```

启动后浏览器打开 **http://127.0.0.1:8766** 即可使用；首次需以管理员身份运行 `防火墙放行.bat`（仅局域网访问时需要）。

### 4. 重建 RAG 索引（仅当你修改了知识库 / 抓取了新数据）

```bash
.venv\Scripts\python.exe scripts\build_rag_index.py
```

> 该步骤需要消耗 Embedding 额度（约 600+ 分片），耗时 2~5 分钟；日常使用无需执行。

### 5. 常见问题

| 现象 | 处理 |
|---|---|
| 启动报 `No module named uvicorn` | 依赖没装好，重新执行 `pip install -e .` |
| 问答返回兜底文案 / 提示缺少 Key | `.env` 里 `ZHIPU_API_KEY` 没填或填错 |
| 提示需要登录 | 用手机号 + 验证码登录；本地演示时验证码在 `logs/sms.log` 里 |
| 端口被占用 | 换端口：`--port 8767`，或结束占用 8766 的进程 |

> **注意**：多 worker 部署时 MySQL 会话库天然共享；LLM 并发额度是共享的，请按实际额度设置 `MAX_CONCURRENCY`。

---

## 三、MySQL 会话存储（每一个会话与全部问答都入库）

### 1. 它存了什么

| 表 | 内容 |
|---|---|
| `chat_sessions` | 一个会话一行：访客标识、IP、User-Agent、语言、状态、问答轮次、消息条数、首问/末问、创建与最后活跃时间 |
| `chat_messages` | 会话内每一条提问与回复一行：正文、引用来源（JSON）、意图、耗时、IP、时间 |
| `checkpoints` / `checkpoint_writes` | LangGraph 会话工作状态，保证重启后多轮上下文不丢 |

写入走**后台批处理队列**（默认 30 条一批、0.5 秒一次），请求线程只入队，**不阻塞 SSE 流式输出**；数据库临时不可用时数据留在待写队列重试，再不行就降级为本地 SQLite，服务不会挂。

### 2. 连接配置（`.env`）

```ini
MYSQL_ENABLED=1
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=你的密码
MYSQL_DB=huapu_kefu
```

### 3. 初始化与验证

```bash
# 建库建表（用 .env 里的账号执行；--grant 可打印专用账号授权 SQL）
uv run python scripts/init_mysql_db.py
uv run python scripts/init_mysql_db.py --grant

# 全链路自检：建表 → 写入 → 读取 → checkpointer 跨重启 → HTTP 问答入库
uv run python scripts/test_mysql_session.py --with-chat
```

### 4. 管理端查询

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/sessions?limit=20&keyword=` | 会话列表（按最后活跃倒序） |
| GET | `/api/sessions/{session_id}/messages` | 某个会话的完整问答明细 |
| GET | `/api/sessions-export.csv` | 导出全部会话与问答（Excel 可直接打开） |

配置 `ADMIN_TOKEN` 后需带请求头 `X-Admin-Token`（或 `?token=`）访问。

### 5. 兼容性说明

目标服务器是 **MySQL 5.5**，没有 JSON 列类型，也没有 `json_extract` / `json_table` / `json_arrayagg` 等函数，
因此官方 `langgraph-checkpoint-mysql` 无法直接使用。本项目的 `kb/mysql_checkpointer.py` 按 SQLite 版
checkpointer 的思路自研实现：checkpoint 序列化后存 `LONGBLOB`，全程只用基础 SQL；
`checkpoint_ns` 过长时用 MD5 摘要进主键，避开 InnoDB 767 字节索引上限。

> 依赖注意：`aiomysql 0.3.2` 依赖 `pymysql` 的 `escape_bytes_prefixed`，而 PyMySQL 2.x 把它改成了哨兵字符串，
> 会在转义参数时报 `'str' object is not callable`。因此 `pyproject.toml` 里锁了 `pymysql>=1.1.1,<2`。

---

## 四、接口清单

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查（含 RAG 就绪状态、分片数、会话后端、数据库与认证状态） |
| POST | `/api/auth/send-code` | 发送短信验证码（手机号 + 场景，60 秒内不可重复发送） |
| POST | `/api/auth/register` | 手机号注册（验证码校验通过后建号并直接登录） |
| POST | `/api/auth/login` | 手机号登录（未注册手机号验证后自动建号） |
| POST | `/api/auth/account-login` | 账号密码登录（短信网关接入前的过渡入口） |
| POST | `/api/auth/logout` | 登出（销毁当前登录态） |
| GET | `/api/auth/me` | 查询当前登录状态与用户统计 |
| POST | `/api/chat` | 同步问答（返回 reply + sources） |
| POST | `/api/chat/stream` | 流式问答（SSE：status / token / done） |
| POST | `/api/new` | 新建会话 |
| GET | `/api/sessions` | 会话列表（管理端，需 `X-Admin-Token`） |
| GET | `/api/sessions/{id}/messages` | 会话完整问答明细（管理端） |
| GET | `/api/sessions-export.csv` | 会话与问答 CSV 导出（管理端） |
| GET | `/api/my/sessions` | **当前登录用户自己的历史会话列表**（凭登录令牌，无需管理端令牌） |
| GET | `/api/my/sessions/{id}/messages` | **当前登录用户某个会话的完整问答**（校验会话归属，越权返回 403） |
| GET | `/api/media` | 视频中心 + 应用文献清单（41 条） |
| GET | `/api/industries` | 八大应用领域清单 |
| GET | `/api/industry/{key}` | 领域详情（方案 + RAG 知识补充） |
| GET | `/` | 前端页面 |

> `/api/chat` 与 `/api/chat/stream` 默认要求登录，未登录返回 `401 {"code":"auth_required"}`。
> 登录令牌通过 `Authorization: Bearer <token>` 头传递（也兼容 `X-Auth-Token` 头与 `token` 查询参数）。
> 内网演示时可临时用 `.env` 的 `AUTH_REQUIRED=0` 关闭鉴权。

---

## 五、手机号登录 / 注册

### 5.1 使用流程

1. 前端打开登录面板 → 输入 11 位手机号 → 点击「获取验证码」
2. 服务端下发 6 位验证码（有效期 5 分钟，60 秒内不可重复发送，同一手机号最多试 5 次）
3. 输入验证码 →「登录」或「注册并登录」→ 服务端校验后签发登录令牌
4. 令牌存于浏览器 `localStorage`，后续问答请求自动带上 `Authorization: Bearer <token>`
5. 右上角显示当前用户（手机号脱敏），可随时「退出」

未登录时聊天区会被遮罩覆盖，输入框与快捷按钮置灰，点击任意咨询都会弹出登录面板。

### 5.2 数据落库

| 表 | 用途 |
|---|---|
| `auth_users` | 注册用户，手机号唯一，含昵称、状态、登录次数 |
| `auth_accounts` | 账号密码登录的账号，密码只存 PBKDF2 加盐哈希 |
| `auth_codes` | 验证码，只存 sha256，含有效期、尝试次数、使用状态 |
| `auth_sessions` | 登录态，token 只存 sha256，含过期时间与最后活跃时间 |

验证码与令牌均只存哈希，库被拖走也无法直接冒用；验证码一次性使用，过期即失效。

### 5.3 账号密码登录（短信网关接入前的过渡方式）

短信服务商尚未接入时，用固定账号密码登录进入系统。**手机号验证码登录的完整逻辑全部保留**，
待真实短信服务商接入后继续使用，两种方式并存、互不影响。

账号在 `.env` 中配置，格式为 `账号:密码:显示名`，多项用逗号分隔：

```env
BUILTIN_ACCOUNTS=huapu_admin:HuaPu@2026:系统管理员,huapu_service:HuaPu@2026:客服专员
```

服务启动时自动建号；**改密码只需改这里并重启**，会用新密码覆盖库中记录。

- 密码以 **PBKDF2-HMAC-SHA256（20 万次迭代 + 随机盐）** 哈希入库，数据库里不存明文，也不可逆；
- 连续输错 5 次锁定 5 分钟；
- 「账号不存在」与「密码错误」对外返回**完全相同**的提示，不暴露账号是否存在；
- 每个账号关联一条 `auth_users` 记录，因此会话归属（`visitor_id=u<id>`）与提问统计
  与手机号登录共用同一套逻辑；
- 前端登录面板第三个标签页即「账号登录」，未配置 `BUILTIN_ACCOUNTS` 时该标签自动隐藏。

命令行管理账号：

```bash
python scripts/manage_accounts.py list                    # 查看账号
python scripts/manage_accounts.py set 用户名 '密码' --nickname '显示名'   # 新增/重置
python scripts/manage_accounts.py disable 用户名           # 停用
python scripts/manage_accounts.py enable  用户名           # 启用
python scripts/manage_accounts.py unlock  用户名           # 解除锁定
```

> 短信服务商接入完成后，建议删除 `.env` 中的 `BUILTIN_ACCOUNTS`，
> 该入口会自动隐藏，系统只剩手机号验证码登录。

### 5.4 对接真实短信服务商

`.env` 中把 `SMS_PROVIDER` 改为 `webhook` 并配置网关地址即可，业务代码无需改动：

```env
SMS_PROVIDER=webhook
SMS_WEBHOOK_URL=https://your-sms-gateway.example.com/send
# 可选：网关侧的应用密钥，会作为 Authorization: Bearer 头发送
SMS_WEBHOOK_TOKEN=your-app-secret
# 可选：自定义请求头（JSON 或 K:V,K2:V2）
SMS_WEBHOOK_HEADERS={"X-App-Id":"xxx"}
```

网关收到的报文为：

```json
{"phone": "13800138000", "code": "123456", "scene": "login", "timestamp": "2026-12-08T14:00:00"}
```

默认的 `console` 模式会把验证码打到服务端日志与 `logs/sms.log`，便于内网直接演示。

> **上线前必做**：对外提供服务前必须切到 `webhook`，否则真实用户收不到验证码。
> 改完后访问 `/api/health`，确认 `sms.delivery_ready` 为 `true`；为 `false` 时响应里会带
> `sms.hint` 说明缺什么配置。

### 5.5 历史会话：退出后重新登录仍能找回对话

会话与全部问答本来就落在 MySQL 的 `chat_sessions` / `chat_messages` 表里，
退出登录只是销毁了浏览器里的登录令牌，**对话记录本身不会丢**。
前端「历史会话」抽屉把这件事变成了用户能感知的功能：

| 场景 | 行为 |
|---|---|
| 登录后 | 自动把当前会话已入库的问答恢复到聊天区 |
| 刷新页面 | 同上（令牌仍在本地即自动恢复） |
| 退出登录 | 清空聊天区（屏幕内容属于上一个账号，不留给下一个登录者） |
| 重新登录 | 自动恢复上一次退出前的对话内容 |
| 点「历史会话」 | 左侧抽屉列出本人全部会话（首问摘要 + 时间 + 轮次），点击即加载该会话对话 |
| 点「＋ 新建会话」 | 切到一个干净的新会话，旧会话记录仍保留在列表里可回看 |
| 换账号登录 | 只看得到新账号自己的会话，账号之间完全隔离 |

后端新增两个**用户级**接口，与管理端接口（需 `X-Admin-Token`）分开：

```
GET /api/my/sessions                  # 本人的会话列表
GET /api/my/sessions/{id}/messages    # 本人某会话的完整问答（校验归属，越权 403）
```

安全约束：

- 必须携带登录令牌，未登录返回 `401`
- 读取会话前校验 `visitor_id` 是否为本人（`u<user_id>`），不是本人返回 `403`
- 列表与明细都不回传 `client_ip` / `user_agent`
- 归属关系由服务端根据登录态判定，不接受前端传入的用户标识

---

### 5.6 同时运行开发实例与正式实例

两个端口可以同时跑，互不干扰：

```bash
# 开发实例（改代码自动重载）——  http://127.0.0.1:8765
uv run uvicorn server:app --host 0.0.0.0 --port 8765 --reload

# 正式实例 ——  http://127.0.0.1:8766
.venv/Scripts/python.exe -m uvicorn server:app --host 0.0.0.0 --port 8766
```

历史上「多实例 + `--reload`」正是 MySQL 元数据锁死锁的触发条件（重载时执行的建表 DDL
撞上另一实例持有的表锁）。该缺陷已根治，双实例并存 + 热重载已通过回归：

```bash
python scripts/test_dual_instance.py   # 8/8 通过
```

> **依赖版本务必注意**：`uv run` 会按 `pyproject.toml` 重新同步依赖。
> PyMySQL **1.2.0 起**把 aiomysql 依赖的 `escape_bytes_prefixed` 改成了哨兵字符串
> （见 https://github.com/PyMySQL/PyMySQL/issues/1274 ），而 aiomysql 最新版仍是
> 0.3.2、尚未适配，调用时抛 `'str' object is not callable`，表现为所有问答都返回兜底文案。
> 因此依赖被锁定为 `pymysql>=1.1.1,<1.2`，`uv.lock` 也已同步。
> **不要放宽这个上界**，除非确认 aiomysql 已经适配。

---

## 六、目录结构

```
PythonProject/
├── server.py              # FastAPI 服务：路由、限流、SSE、会话入库、登录鉴权、静态资源
├── agent.py               # LangGraph 工作流：节点、路由、系统提示词
├── llm_client.py          # 智谱客户端封装
├── kb/
│   ├── rag.py             # RAG 核心：清洗、分片、向量化、混合检索
│   ├── knowledge.py       # 检索接口封装（带来源溯源）
│   ├── mysql_config.py    # MySQL 连接配置（读 .env）
│   ├── mysql_store.py     # 会话与问答明细存储（连接池 + 后台批量落库）
│   ├── mysql_checkpointer.py  # MySQL 5.5 兼容的 LangGraph checkpointer
│   ├── auth_store.py      # 手机号认证：用户 / 验证码 / 登录态存储
│   ├── sms.py             # 短信网关（console / webhook 可插拔）
│   ├── orders.py          # 订单数据 + 双要素归属校验
│   ├── company.py         # 公司信息
│   ├── products.py        # 产品目录
│   ├── news.py            # 新闻资讯
│   ├── support.py         # 售后服务
│   └── data/              # 知识库、索引、媒体库、行业数据、sessions.db
├── tools/business.py      # 业务工具集（8 个 @tool）
├── frontend/              # 原生 HTML/CSS/JS 前端（无构建步骤）
└── scripts/               # 抓取与构建脚本、MySQL 初始化与自检脚本
```

---

## 七、数据更新流程

```bash
# 抓取官网全站 → 知识库
python scripts/scrape_official_site.py
# 抓取安谱产品书 → 产品数据
python scripts/scrape_antpedia.py
# 抓取视频/应用文献 → 媒体库
python scripts/scrape_antpedia_media.py
python scripts/refresh_media_covers.py
# 抓取官网应用中心 → 应用方案
python scripts/scrape_applications.py
python scripts/build_industries.py
# 重建 RAG 索引（以上完成后必做）
python scripts/build_rag_index.py
```

---

## 八、上线检查清单

- [ ] `.env` 中的 `ZHIPU_API_KEY` 已在服务端配置，**不要提交到仓库**（`.gitignore` 已排除）
- [ ] `.env` 中 `MYSQL_PASSWORD` 已填对，`uv run python scripts/init_mysql_db.py` 能建库成功
- [ ] `AUTH_REQUIRED=1`（必须登录才能咨询），如需开放模式临时置 0
- [ ] `SMS_PROVIDER` 已切换到 `webhook` 并配好真实短信服务商地址（内网演示可先用 `console`）
      —— 切换后访问 `/api/health` 确认 `sms.delivery_ready` 为 `true`
- [ ] 过渡用的 `BUILTIN_ACCOUNTS` 已处理：短信服务商接入后删掉该配置，
      「账号登录」入口会自动隐藏，只保留手机号验证码登录
- [ ] `ADMIN_TOKEN` 已改成随机值并妥善分发
- [ ] 前端部署在 HTTPS 反向代理后（Nginx），并配置 `X-Accel-Buffering: no` 以保证 SSE 不断流
- [ ] 如需跨域嵌入前端站点，设置 `ALLOWED_ORIGINS=https://your-domain.com`（跨域时浏览器需允许 `Authorization` 头，已在 CORS 中放行）
- [ ] 防火墙/安全组仅放行必要端口
- [ ] MySQL 库纳入定期备份（会话与问答是业务记录）
- [ ] 压测 `/api/health` 与 `/api/chat` 的实际并发表现
- [ ] 确认**同一份代码只有一个服务实例在连同一个库**（多实例/热重载会重复触发建表，见下文）

### 8.1 运维陷阱：MySQL 元数据锁（MDL）死锁

本项目踩过并已修复一个会直接冻结整个会话存储的坑，记录在此避免回退：

**现象**：管理端会话列表、会话写入全部无响应，但 `/api/health` 仍返回 `ok`；
MySQL `SHOW PROCESSLIST` 里大量查询显示 `Waiting for table metadata lock`。

**成因链**：

1. 连接池 `autocommit=False`，读路径执行完 `SELECT` 后没有 commit/rollback；
2. 连接带着**未结束的事务**回到池中，持续持有表的元数据锁（MDL）；
3. 服务启动时执行 `CREATE TABLE IF NOT EXISTS`，DDL 需要**排他** MDL → 永远等不到；
4. MySQL 5.5 中挂起的 DDL 会继续阻塞该表的**所有**后续读写 → 整表冻结。

多实例（尤其是开着 `--reload` 的开发实例）、或服务重启时都可能触发。

**已做的修复**：

- `kb/mysql_store.py` / `kb/mysql_checkpointer.py` 增加 `_conn()` 上下文管理器，退出时统一 `rollback()`，
  保证连接归还时事务一定已结束；
- 建表改为**先查 `information_schema` 再决定是否 DDL**，表已存在就完全不发 DDL；
- DDL 前设置 `SET SESSION lock_wait_timeout = 10`，拿不到锁就快速失败而不是无限挂起。

**回归验证**：`python scripts/stress_mdl.py` —— 并发读写期间执行建表 DDL 必须能立即返回，
且 `information_schema.innodb_trx` 中不得有超过 30 秒的僵死事务。

### 8.2 运维：清理测试数据

开发/回归过程会在生产库里留下会话记录，用下面的脚本按"是否有真实用户归属"清理：

```bash
python scripts/clean_test_data.py             # 预览将删除哪些（dry-run）
python scripts/clean_test_data.py --execute   # 真正删除
```

---

## 九、已知限制

- 订单数据目前是**演示数据**（`kb/orders.py`），接入真实 CRM 需替换数据源并保留双要素校验逻辑
- MySQL 5.5 单机写入能力有限，超大规模场景建议升级 MySQL 8 / PostgreSQL 并改用官方 checkpointer
- 公开上线前建议在反向代理层增加人机校验，进一步防刷
- 短信网关默认 `console` 模式只写日志，**公网发布前必须换成真实服务商**，否则用户收不到验证码
- 登录令牌有效期 7 天且存在服务端表中，清单数据建议定期清理过期记录
- 验证码与令牌只存哈希，服务端无法反查明文；忘记登录态时只能让用户重新获取验证码
