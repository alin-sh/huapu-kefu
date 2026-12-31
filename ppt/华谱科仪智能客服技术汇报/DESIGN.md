# DESIGN.md — 华谱科仪智能客服技术汇报

## 一、全局视觉约定

### ① 画布与安全区
- 画布 1280×720，padding 上下左右各 60px
- 四区纵向：页眉（导航小字）y 60–80｜标题区 y 90–150（标题下 1px 贯通细线）｜正文区 y 164–660｜页脚 y 670–700（顶边 y=670）
- 内容区宽 1160px，内容块底边 ≤ y=660

### ② 配色方案（深海商务蓝 + 华谱金点缀）
| 槽位 | 取值 | 用途 |
|---|---|---|
| 底色 | `#FFFFFF` | 页面主背景 |
| 正文色 | `#26282E` | 标题 / 正文 |
| 主色 | `#1F3B63` | 深蓝，标题条 / 编号 / 结论条底 / 图表主系列 |
| 辅色 | `#4A73A8` | 图表第二系列 / 辅助色块 |
| 强调色 | `#C9A86A` | 华谱金，仅用于核心数字与关键标注（一页 ≤1 处） |
| 浅色 | `#E8EDF4` | 卡片底 / 衬底 |
| 分隔 | `#D3DBE5` | 细线 / 表格线 |

辅助：
- 正文次级文字 `#5A6472`
- 图表第三系列 `#8FA8C6`
- 语义色：成功 `#2E7D5B`、告警 `#C0392B`

### ③ 字体系统
- 中文标题：微软雅黑 Bold
- 中文正文：微软雅黑 Regular
- 西文数字：Arial
- 字号阶梯：封面主标 60｜页标题 34｜段内小标题 26｜正文 19｜注释/来源 14｜KPI 大数字 46

### ④ 视觉母题
「主标题下 1px 贯通细线 + 右下角章节导航小字」全篇复用。细线仅落标题一处，不下放到卡片。

### ⑤ 配图清单
| 文件 | 用途 | 生成方式 | 真实内容 | 使用页 |
|---|---|---|---|---|
| assets/ui-main.png | 证据 | 现有系统截图 | 智能客服工作台主界面（3D 产品矩阵 + 问答 + 快捷入口） | P03 |
| assets/ui-handoff.png | 证据 | 现有系统截图 | 低置信拒答时自动出现转人工卡片 | P06 |

### ⑥ 叙事主线
「一套自研的企业级 AI 客服，核心不在能不能答，而在答不上来时怎么办、答错了谁负责」

---

## 二、逐页设计

### P01 封面
- type: cover / role: hero / rhythm: peak
- visual: 左 60% 标题区 + 右 40% 深蓝色块构成非对称
- anti_pattern: 禁止罗列技术栈标签；禁止居中对称排版
- description: 主标题「华谱科仪智能客服系统」，副标题「技术建设与难点攻坚汇报」；副信息三条：项目周期、汇报人、汇报日期；右下角标注「面向公司内部技术评审」

### P02 目录
- type: catalog / role: supporting / rhythm: valley
- visual: 4 章节编号 + 细线清单，两列
- anti_pattern: 禁止放图表；禁止纯项目符号列表
- description: 四章 —— 一、系统全貌与业务闭环；二、五大技术难点与解法；三、质量保障与实测数据；四、上线部署与后续规划

### P03 章节过渡 01
- type: section / role: transition / rhythm: transition
- visual: 章节大序号 01 + 章节名 + 一句概述
- anti_pattern: 禁止四卡片预览；禁止铺满正文段落

### P04 系统全貌：这不是一个聊天框，而是一条完整的客服业务链
- type: content / role: supporting / rhythm: valley
- layout: 左侧 58% 真实界面截图（证据），右侧 42% 五层能力说明 + 底部结论条
- visual: ui-main.png 占左 55%（anchor），右侧为分层能力列表
- density: 字数约 260 / 图片 1 张 / 留白约 22%
- anti_pattern: 禁止截图铺满全页；禁止纯文字罗列功能
- description: 讲五层能力：① 访客层（多语言界面、3D 产品矩阵、视频中心）；② 对话层（LangGraph 编排 + SSE 流式逐字输出）；③ 知识层（622 分片 RAG，BM25+向量 RRF 融合，答案带官网来源溯源）；④ 业务层（订单查询双重校验、联系方式、产品目录等工具调用）；⑤ 存储层（MySQL 全量落库，会话与消息可追溯）

### P05 五层能力逐层拆解：每层解决一个独立的工程问题
- type: content / role: supporting / rhythm: valley
- layout: 五行分层结构图（左侧层名条 + 右侧能力与对应技术）
- visual: #15 分层结构图，占宽 100%，图形主体
- density: 字数约 300 / 图片 0 / 留白约 20%
- anti_pattern: 禁止五张等宽卡片横排；禁止只写技术名不写解决什么问题
- description: 逐层写清「这层要解决什么 → 用了什么技术 → 现在什么状态」。访客层解决产品理解门槛（3D 展示 + 视频 + 文献）；对话层解决多轮与流式（LangGraph 状态机 + SSE + MySQL Checkpointer）；知识层解决答案可信（分片 + embedding-3 + BM25/向量 RRF）；业务层解决结构化查询（LangChain 工具调用 + 订单双凭证校验）；存储层解决数据可追溯（远程 MySQL 会话/消息全量落库 + 后台批量写）

### P06 章节过渡 02
- type: section / role: transition / rhythm: transition
- visual: 章节大序号 02 + 章节名 + 概述
- anti_pattern: 禁止罗列难点清单

### P07 难点一：模型会「一本正经地编参数」—— 用真实数据标定置信度阈值
- type: content / role: hero / rhythm: peak
- layout: 上半 45% 数据对比图 + 下半 55% 方案说明三步
- visual: Chart 横向条形图，领域内 18 条 vs 领域外 20 条相似度分布，标出 0.44 阈值分界线
- density: 字数约 300 / 图表 1 个 / 留白约 18%
- anti_pattern: 禁止把阈值写成拍脑袋的「经验值」；禁止只画图不给结论
- description: 用 18 条领域内 + 20 条领域外问题实测 top-1 相似度：领域内最低 0.4710，领域外最高 0.4077，重叠 −0.0633 完全可分，安全区间 [0.42,0.47] 取中点 0.44。方案：低于阈值时不把弱相关片段喂给模型，直接拒答并给转人工路径，答案不携带来源避免误导

### P08 难点二：知识库查不到时服务不能断 —— 转人工与留资闭环
- type: content / role: supporting / rhythm: valley
- layout: 左侧 50% 界面截图（低置信拒答 + 转人工卡片）+ 右侧 50% 闭环四步
- visual: ui-handoff.png 占左 48%（evidence）
- density: 字数约 280 / 图片 1 张 / 留白约 20%
- anti_pattern: 禁止把转人工写成一句客服话术而无落库闭环；禁止截图配文字堆砌
- description: 讲闭环四步：① 低置信触发拒答话术（说明无法从官网资料确认，不猜参数价格）；② 气泡下方自动出现转人工卡片；③ 用户提交姓名/手机号/问题，落库 handoff_leads 表；④ 管理端可查、可跟进。附热线条 400-108-7908

### P09 难点三：数据库并发写入把服务卡死 —— 元数据锁死锁根治
- type: content / role: supporting / rhythm: valley
- layout: 左右问题-归因-解法三段结构
- visual: 问题树/鱼骨式归因结构（#13 鱼骨或 #14 问题树），图形主体
- density: 字数约 290 / 图片 0 / 留白约 22%
- anti_pattern: 禁止把技术故障写成流水账；禁止只写「已修复」不给机理
- description: 现象：多实例并存时 MySQL 元数据锁互相等待，问答全面失败。三个根因与解法：① 热重载并发建表 → 改为先查 information_schema 再决定是否 DDL；② 未结束事务持有 MDL → 连接归还前统一 rollback；③ 同步 checkpointer 占事件循环 → 改为异步写入。另修掉 PyMySQL 1.2 与 aiomysql 0.3.2 不兼容（1.2 把 escape_bytes_prefixed 改成哨兵字符串，抛 'str' object is not callable），锁 pymysql<1.2

### P10 难点四：退出登录后历史会话找不回来 —— 用户级会话归属体系
- type: content / role: supporting / rhythm: valley
- layout: 左侧流程带（提问→落库→登出→重登→找回） + 右侧隔离规则
- visual: #22 流程箭头带，图形主体
- density: 字数约 270 / 图片 0 / 留白约 20%
- anti_pattern: 禁止把「找回历史」写成清缓存；禁止忽略越权风险
- description: 补三个接口：GET /api/my/sessions（会话列表）、GET /api/my/sessions/{id}/messages（消息明细），归属由服务端按 Token 判定，不信任前端传参。隔离规则：非本人会话返回 403，未登录问答返回 401。浏览器回归实测：退出后重登自动恢复对话，仍可切换其他历史会话，换账号看不到对方数据

### P11 难点五：回答可能违规 —— 输入输出双向合规拦截
- type: content / role: supporting / rhythm: valley
- layout: 左右双列（输入侧 / 输出侧）+ 底部一条词表说明
- visual: 双列对照结构 + 底部判断句
- density: 字数约 260 / 图片 0 / 留白约 22%
- anti_pattern: 禁止罗列几十个词；禁止只做输入侧拦截
- description: 输入侧拦截提示注入（越狱、系统提示词套取）与明显违法内容，并收紧意图路由，27 条跨领域问题全部拦截、31 条业务问题零误伤。输出侧检测广告法绝对化用语与无依据价格承诺，命中后自动重写一次，仍不合格则词组替换兜底；重写发生在写入会话历史之前，历史里只留合规版本。关键细节：只匹配词组不匹配单字，「最高耐压 600 bar」是技术参数不能拦，「最佳/最优」才是违规

### P12 章节过渡 03
- type: section / role: transition / rhythm: transition

### P13 质量保障：186 项自动化回归，把「人工点一遍」变成「一条命令」
- type: content / role: hero / rhythm: peak
- layout: 上半横向柱状图（各套件用例数）+ 下半关键指标带 + 结论条
- visual: Chart 柱形图，6 个测试套件用例数
- density: 字数约 250 / 图表 1 个 / 留白约 18%
- anti_pattern: 禁止把测试通过率写成「基本稳定」；禁止无数据的自夸
- description: 六套自动化回归：接口层 40×2（8765/8766 双实例）、浏览器 UI 23、历史会话 UI 19、认证 UI 42、MySQL 会话 16、双实例热重载 8，合计 186 项全通过。测试过程中真实抓到并修掉 3 个缺陷：留资弹窗状态未复位、跨领域词表连续子串失效、Playwright 选择器误匹配上一条气泡

### P14 当前状态与上线准备度
- type: content / role: supporting / rhythm: valley
- layout: 阶段计划弧 / 状态胶囊组 + 已达成能力清单
- visual: 阶段状态清单 + 胶囊组，图形主体
- density: 字数约 280 / 图片 0 / 留白约 20%
- anti_pattern: 禁止把未完成项藏起来；禁止罗列未验证的承诺
- description: 已就绪：622 分片 RAG、双实例运行、MySQL 全量落库、登录鉴权、转人工留资、合规拦截、9 种语言。功能完备度已达官网问答与售前导购上线标准；涉及价格承诺、参数确认、技术故障场景需补真实数据源后再开放。上线前待办（依赖资源）：更换 ADMIN_TOKEN、接入真实短信网关、Nginx 配置 X-Accel-Buffering: no、MySQL 定期备份

### P15 后续规划：把一次性交付变成可持续运营
- type: content / role: supporting / rhythm: valley
- layout: 三段阶梯（P0 已完成 / P1 可运营 / P2 平台化）
- visual: #23 阶梯推进图，图形主体
- density: 字数约 270 / 图片 0 / 留白约 20%
- anti_pattern: 禁止承诺未验证的工期；禁止堆砌功能名词
- description: P0 已完成（置信度拒答、转人工留资、合规拦截）；P1 知识库运营后台（上传编辑下架即重建索引）、badcase 回流、检索命中统计、50 条评测集量化准确率；P2 坐席工作台、真实工单系统、微信与公众号渠道接入。每段标明前置依赖与负责人建议

### P16 结束页
- type: ending / role: hero / rhythm: peak
- visual: 主色深蓝全出血 + 一句主张
- anti_pattern: 禁止塞联系方式二维码；禁止再放 KPI
- description: 回扣主线一句：真正的企业客服，衡量的不是答得多漂亮，而是答不上来时能不能接得住、答错了能不能追回责。下方标注项目与系统访问方式
