# 生产发布流水

按时间倒序记录已经完成的发布。新增发布时记录日期、操作人、源码提交、插件版本或镜像标识、配置差异、测试及健康检查、实际文件校验值、备份记录编号和回滚范围。实际主机账号、连接详情、备份路径保存在受限运维记录中。当前运行事实和通用流程见[运维说明](../OPERATIONS.md)。

## 2026-12-22 主动插话打扰风险上限调整

用户确认独占维护窗口后由 Codex 执行。发布提交 `898075805ffa4f0444e2f2bd4a2df1d55159e17c`（PR #19）与测试提交 `5b9632c` 的文件树一致。只更新 companion v0.6.1 的 `social.py`，把主动插话的 `interruption` 上限从 0.40 降至 0.25。普通接话、直接 @、冷场开题和冷却规则均未改变。

在 `5b9632c` 上使用 Python 3.12.15 和 AstrBot 4.29.3 运行 `python -m unittest discover -s tests/unit -v` 和 `python -m unittest discover -s tests/integration -t . -v`，分别通过 122 项和 173 项。服务器用合成分数验证已部署文件，主动插话在 0.25 通过，0.251 和 0.40 跳过，普通接话在 0.50、冷场开题在 0.30 通过评分检查。未发送 QQ 测试消息。

北京时间 15:14:53 重启 AstrBot 4.29.3。三个自研插件均已加载，WebUI 返回 HTTP 200，OneBot 有一条活动连接。companion 配置校验值未变，未迁移数据库。生产 `social.py` 的 SHA-256 为 `0adf5cee557af038a6edc7614e8b0ba15ee3d41a5db548fee52f0bd092c5234a`。

15:15:07，companion 的社区资讯刷新任务记录一次 `HTTPError`，该轮刷新失败。该任务独立于插话评分，每 6 小时重试，复验时尚未确认下一次刷新结果。

备份记录编号 `interruption-20261222-01`。恢复前核对后续变更和备份清单，仅恢复原 `social.py`（SHA-256 `5ab80e37fca4c9d626e19f5201dd9eb7f0143d61d965fae5fbcf6c817644028e`），重启 AstrBot 并复验。保留配置与数据库。

## 2026-12-19 普通成员搜索与游戏资料联网核实

用户确认独占维护窗口后由 Codex 执行。北京时间 16:22:58 重启 AstrBot 4.29.3，加载 companion v0.6.1 和游戏资料插件 v0.1.1。发布提交 `70bf726cbd2f2b9186ac920ee6727b217cce82d2`（PR #17）与 `5e6597b` 的文件树一致。话题插件保留 v0.2.0，SnowLuma 未重启。

沿用当天启用的 DeepSeek 搜索和普通成员工具名单。游戏资料无匹配或过期时，模型可按当轮权限联网核实。companion 移除已停用的搜索工具，并在调用内置搜索前过滤 `ori_question`。本次仅更新下表中的文件。AstrBot 和三个自研插件的配置文件 SHA-256 均未变化，未执行数据库迁移。

在发布提交上使用 Python 3.12.15、AstrBot 4.29.3 运行 `python -m unittest discover -s tests/unit -v` 和 `python -m unittest discover -s tests/integration -t . -v`，分别通过 122 项和 173 项。覆盖搜索停用、参数过滤、话题历史共存和两个插件移除最后一个工具后的私聊回复。生产容器内 16 个 Python 文件编译通过。未发起收费搜索或发送 QQ 测试消息。

重启约 30 秒和 60 秒后两次复验，WebUI 均返回 HTTP 200，OneBot 均有一条活动连接。三个自研插件版本正确，未见加载失败。游戏资料和话题插件授权的两个群一致，均在 AstrBot 白名单内。游戏资料库记录 4 个来源，失败数为 0。两个发布插件的 21 个仓库文件 SHA-256 均与发布提交一致。

| 更新文件 | 生产 SHA-256 |
|---|---|
| companion/`_conf_schema.json` | `dbfa4112cfdfcca32560822044847dc57944ca9e0b6423ff6fa871e6a9cf4988` |
| companion/`main.py` | `1a33b4d6ea02de1ed2ced501da01ee2d674a9028998a4344978ca63502ee857a` |
| companion/`metadata.yaml` | `d6dc8044c2e7285f283ad91cdd1e0a4f90f28e8e24cadebab55aea43fe30e402` |
| game_knowledge/`main.py` | `3953949b9f2f5df8dc433d8be051a21dbddce9b7908188eb01f3de6a0e793098` |
| game_knowledge/`metadata.yaml` | `c05b8a606cce275a0a74798be30dc6dd380a4332a03978a621c9ad777ff10996` |

备份记录编号 `search-20261219-02`。回滚前核对后续变更和受限目录中的校验清单，恢复表中 5 个文件至 companion v0.6.0 和游戏资料插件 v0.1.0，重启 AstrBot 并复验。保留搜索配置、聊天、记忆和游戏资料数据库。恢复旧版本后，companion 不再过滤 `ori_question`。如需关闭搜索，另按 `search-20261219-01` 处理。

## 2026-12-19 开启普通成员网页搜索

用户确认独占维护窗口后由 Codex 执行。北京时间 12:53 仅重启 AstrBot 4.29.3。生产代码保持不变，companion v0.6.0、话题 v0.2.0 和游戏资料 v0.1.0 的入口文件按 LF 校验，均与已合并的 `037bd561645b8f32ed73cb9f646422b673f29e38` 一致。

启用 `provider_settings.web_search`，沿用 DeepSeek，在 companion 的 `memory_tools` 追加 `web_search_deepseek`。与备份逐项比较，仅以上两项发生变化。未修改人设、数据库或管理员权限。普通用户可通过模型发起收费搜索。未部署新的查询回复代码。

两次复验均确认 WebUI 返回 HTTP 200、OneBot 有一条活动连接，三个自研插件已加载，未见插件加载失败。SnowLuma 未重启。发布前以 `037bd56` 为基础的工作树通过 122 项单元测试和 171 项 SDK 集成测试，使用模拟搜索和发送，未请求真实搜索服务或发送 QQ 测试消息。

备份记录编号 `search-20261219-01`。变更后配置的 SHA-256 如下，服务器受限备份中保存变更前后校验清单。

| 配置 | SHA-256 |
|---|---|
| AstrBot | `13642a53094cfcc21b14fa4a3aeb710c42ac6d720057d7ce027c88719c908b81` |
| companion | `903401feb484d33229a9f649df5355b1890956227473dd2960740e365f5c4aa7` |

回滚时核对后续变更，关闭搜索开关，从 companion 普通成员名单移除该搜索工具并重启 AstrBot。保留其他配置和所有数据库。

## 2026-12-17 话题插件保留已授权工具

本次发布由 GitHub 用户 TreesJasp3r 授权，Codex 执行。北京时间 01:09 重启 AstrBot 4.29.3，加载话题插件 v0.2.0。发布提交 `f37fecead2e7142d98c217b65da660a57e83af19`（PR #14），与已验收的 `8e7dcf1` 文件树一致。发布前在 Windows 隔离环境使用 Python 3.12.15 和 AstrBot 4.29.3 复跑 `python -m unittest discover -s tests/unit -v` 和 `python -m unittest discover -s tests/integration -t . -v`，分别通过 105 项和 161 项。生产容器内 6 个 Python 文件全部通过语法检查。

本次仅更新话题插件。引用历史时保留已授权工具。会话关闭或来源工具停用后，已运行的后台代理最多可向原会话尝试一次纯文字发送，同一原始请求共享次数。重置、清除历史、取消或权限读取失败时禁止发送。话题插件与 companion 配置均与备份逐字节一致。未迁移数据库。

话题插件及 companion v0.6.0 加载成功。重启后两次核对 WebUI 均返回 HTTP 200，OneBot 均有一条活动连接，两个已配置群均符合授权条件。SnowLuma 未重启。未发送真实 QQ 测试消息。日志复查发现 self_learning 的模型接口报告 HTTP 401（API 密钥无效）。按检查时最近 24 小时统计，重启前有 19 条同类日志，重启后有 3 条。未发现话题插件报错，未修改模型配置。

备份记录编号 `topic-tools-f37fece-20261216T170741Z-Niex9nkB`。服务器保留原插件目录、代码及配置备份、切换前后文件清单和核验记录。回滚时核对后续变更与备份校验值，恢复原 v0.1.0 插件目录并重启 AstrBot，保留当前配置、聊天和记忆数据。

生产目录全部 9 个文件的 SHA-256 与发布提交一致。变更文件如下。

| 文件 | SHA-256 |
| --- | --- |
| README.md | `9251903ef1550c22f422947cbed84e794b56d70cf23eaf0c9fb545ddd342fa6a` |
| background.py | `8f252596ce82b4a50ed276397636083d9b481431e525ad5bfb6ab186da428a60` |
| core.py | `9a3b37591b593e79b604581c2aa3740995d29fdc1418774f2a47a07f11a80de0` |
| main.py | `19f1b6b97664abb0b53e57dbdc774c4d51d11e35a2addba55e42f3e324fa8b02` |
| metadata.yaml | `b29bbe1c68b317f1e4f24c5d91d6e4b073c530e99274bd61948b40151fc2f26c` |
| request_guard.py | `4c04c5166818f398f7cd088b893f3390e6f76a91cf35f5654eec69353404f487` |

## 2026-12-04 QQ +1 自动跟随群授权

发布提交 `86b45859e283ec8e1f1c8c94bb809b5439d0588e`（PR #12）。已验收的代码提交为 `63e94c5`，104 项离线单测及 150 项 AstrBot SDK 集成测试通过。覆盖新增群授权、撤销授权和显式授权条件。

更新 companion 主文件及配置 schema，将 `qq_plus_one_sessions` 设为 `["*"]`。+1 现在跟随 AstrBot 当前有效的 QQ 群授权，发布时涵盖两个群。备份记录编号 `qq-plus-one-follow-auth-20261203T210254Z-nlpld4t4`，恢复原文件和配置后重启 AstrBot 可回滚。

部署文件 SHA-256 与发布清单一致。重启后插件加载成功，WebUI 返回 HTTP 200，OneBot 恢复一条活动连接，验收窗口内 AstrBot 错误标记为 0。

## 2026-12-04 QQ 群 +1 扩围

测试群验收通过后，将 `qq_plus_one_sessions` 从一个测试群扩展到当前全部两个获 AstrBot 授权的 QQ 群。代码继续使用 `4f2de8b`。本次按已有群授权名单配置 +1，今后新增授权群时需一并更新 +1 专用名单。

本次仅更新 companion 的 +1 群白名单。备份记录编号 `qq-plus-one-all-groups-20261203T205758Z-cg966v1o`。重启 AstrBot 后，companion 加载成功，WebUI 返回 HTTP 200，OneBot 恢复一条活动连接，验收窗口内 AstrBot 错误标记为 0。回滚可恢复该次备份的 companion 配置，再重启 AstrBot。

## 2026-12-04 QQ 群 +1 测试发布

发布提交 `4f2de8b1f64dc185e2c680cd0fffe98ba0bf5c94`，包含 PR #8 和 #9。AstrBot 4.29.3，companion v0.6.0。合并提交的插件及测试文件与通过 104 项离线单测和 149 项 SDK 集成测试的 `ba3049a` 一致。

从仓库发布 companion 的五个文件，并仅在原有授权内的一个测试群打开 `qq_plus_one_enabled`、填写 `qq_plus_one_sessions`。+1 全天可用，按每段的 180 秒内存冷却跟发。普通主动发言沿用现有时段。发布前保存原插件文件与 companion 配置，备份记录编号 `qq-plus-one-20261203T205425Z-2nxnz35c`。回滚时从该备份恢复原有文件与配置，移除本次新增的 `plus_one.py`，然后重启 AstrBot。

部署文件 SHA-256 与发布清单一致。AstrBot 重启后 companion 初始化成功，WebUI 返回 HTTP 200，OneBot 恢复一条活动连接，启动验收窗口的 AstrBot 错误标记为 0。真实 QQ +1 由用户在测试群验收。

## 2026-12-02 话题图片功能发布

发布提交 `1371a08db45a16878dd09c749cf0c0536d938871`（PR #5），AstrBot 4.29.3。发布前对合并提交完成 100 项离线单测、130 项 SDK 集成测试和合成回放。部署时核对五个变更文件的 SHA-256，重启后两个插件成功加载，WebUI 返回 HTTP 200，OneBot 恢复活动连接。

新增配置 `image_provider_id` 保持为空。文字话题与 companion 配置沿用原值。发布窗口未发送 QQ 测试消息。备份包含受影响的插件文件和两份插件配置。回滚恢复这些文件并重启 AstrBot，保留数据库。校验值、备份位置和具体回滚命令见该次受限发布记录。

## 2026-11-30 文字话题上下文发布

从 `554f84c` 发布 companion v0.6.0 和话题上下文插件 v0.1.0。初次安装保持默认禁用，启用需要明确授权群和已配置的分类模型。发布时核对插件文件校验值、插件加载和 WebUI HTTP 检查。OneBot 端口已监听，发布窗口未观测到活动连接。后续启用状态以[当前生产](../OPERATIONS.md)为准。

回滚范围为话题插件及配套 companion 代码、配置。具体快照和恢复入口见该次受限发布记录。

## 2026-11-29 生产目录授权

- 已通过命名 ACL 授予指定操作账号读写权限，并为现有目录设置默认 ACL。应用使用限制模式创建文件或目录时，应核对实际权限。
- 授权范围仅限生产根目录。核查或撤回权限前，在受限运维记录中确认目标账号及授权前的 ACL 快照。

## 2026-11-28 生产目录迁移

- AstrBot 和 SnowLuma 的 Compose 文件随生产目录迁移，旧路径保留兼容链接。AstrBot 对共享数据目录读写，SnowLuma 只读挂载该目录，旧 NapCat 容器停用。
- 已确认迁移前后的数据目录 inode 与插件文件哈希一致，服务健康检查通过。迁移后曾等待 QQ 重新登录。登录后应复核 OneBot 连接。
- 如需回退目录，从受限运维记录取得迁移前 Compose 备份及校验记录。协调停服后移动同一份数据，再恢复 Compose 路径并重建容器。保留迁移后写入的数据。

## 2026-11-03 12:24 接话价值门槛修正

继续本轮授权排查与发布：12:22:11 的 followup 因 value=0.3 小于 0.35 而被拦，尽管 addressed=0.9。去掉 followup 的内容价值门槛，并同步提示词明确普通短答可继续对话；保留 addressed≥0.6、interruption≤0.5、动作选择、有效分数及其他授权/节奏检查，interject/idle 不变。不是强制覆盖模型 skip。

`python3 -m unittest discover -s tests/unit -v` 73 项通过；相同镜像的独立断网容器运行 `python -m unittest discover -s tests/integration -t . -v` 75 项通过。两次真实决策 API 合成输入验证：回答机器人问题得到 followup（0.8/0.2/0.1/0.1）并 accepted；明确叫另一群友得到 skip。未发送 QQ 测试消息。基线仍为 5cc888b 加工作区修改。

仅更新 social.py，SHA256 `6904743ffb8de33ce6dd5533fb5599fe52e5f6fe53660fd35d0d4592f838a4e0`。备份 `<对应的 followup-value 备份目录>/` 含上一版文件及 manifest；回滚只恢复 social.py 并重启 AstrBot，不恢复数据库。

发布复验：12:24:24 companion 初始化成功，12:24:31 SnowLuma WS 重连，AstrBot running、管理服务 HTTP 200，检查窗口未见 ERROR/Traceback。上线后已有决策日志，仍有 model_skip；不将服务健康和合成验证等同于所有自然接话已解决。

## 2026-11-03 12:20 接话门槛补充修复

用户反馈首轮修复无效。部署后诊断在 12:19:12 捕获模型 action=followup、addressed=0.65、interest=0.5、value=0.55、interruption=0.3，却被代码 0.75 的 addressed 门槛拒绝。另有 model_skip 记录，不声称此次修改能覆盖所有拒答。

延续本轮上线授权，仅将 social.py 的 followup addressed 门槛从 0.75 改为 0.60；内容价值、打扰风险、指向他人限制和 interject 门槛不变。以实际数值编写 RED→GREEN 回归，`python3 -m unittest discover -s tests/unit -v` 72 项通过；同镜像独立断网容器运行 `python -m unittest discover -s tests/integration -t . -v` 74 项通过，新增用例走真实判断/唤醒/回复检查链路，只模拟模型 I/O。测试版本仍为基线 5cc888b 加工作区修改。

备份 `<对应的 followup-threshold 备份目录>/` 含上一版 social.py 与前后哈希清单。回滚只恢复该文件并重启 AstrBot，不恢复数据库。部署前核验差异恰好为这一处阈值，social.py SHA256 为 `f06914999e4800ff1c0124bea0fa66a03e3159884fd4ed152be5f708c36b9607`；main.py 沿用上一轮。

上线复验：12:21:15 companion 初始化成功，12:21:22 SnowLuma WS 重连；管理服务 HTTP 200、OneBot 恰好一条已建立的连接，检查窗口内无 ERROR/Traceback。使用已安装 social.py 回放该数值组合得到 followup / accepted。未发送真实 QQ 测试消息，尚未验证自然聊天端到端回复。

## 2026-11-03 未 @ 连续接话修复发布

用户明确授权备份、部署两个插件文件并重启 AstrBot。12:14（北京时间）已备份并更新 `main.py`、`social.py`，保留生产配置、数据库、其他插件及 SnowLuma 进程。部署前核验旧文件与排查时哈希一致，使用服务器文件锁串行执行；这是本次临时发布锁，不代表已建立统一发布系统。

来源：基线 `5cc888b8e48335b1f36609538bf48d9a6a285bd2` 加已测试的未提交工作区修改；用户直接批准本次两文件发布。70 项离线单元测试和同镜像独立断网容器中的 73 项 SDK 回归通过。修复保留 20 条决策上下文、显式传递当前目标消息、明确无 @ 语义承接，并增加拒绝原因日志。180 秒窗口、10 分钟/12 次限制保持原值。

备份：`<对应的 followup-context 备份目录>/`，包含原两文件及前后哈希清单。回滚仅将该目录的 `main.py`、`social.py` 恢复到 `data/plugins/astrbot_plugin_deepark_companion/` 后重启 AstrBot，不恢复数据库。执行回滚前核对是否已有后续更新。

已部署 SHA256：
- main.py：`8a0b66b806aa672acf41319357d2bab02e4ef41a7c70bef86be695a8f2d78ed5`
- social.py：`016c58c072d16194fe283e3ef4ae44215b51c2e3db68f66b50e049ce8eb26547`

发布后验证：AstrBot 于 12:14:14 重启，12:14:27 companion 初始化成功，12:14:34 SnowLuma 反向 WS 重连成功；两容器 running、RestartCount=0，管理服务 HTTP 200，AstrBot 恰好一条已建立的 OneBot 连接。启动后检查窗口内 AstrBot ERROR/Traceback 为 0，线上两文件 SHA256 与测试版本一致。重启期间 SnowLuma 的临时 ECONNREFUSED 随重连恢复。未主动发送 QQ 验收消息，连续自然群聊效果尚待用户实际使用验证。

## 2026-11-03 SnowLuma 替换 NapCat（登录及只读链路验收通过）

用户授权迁移协议端。服务器已完成配置切换；用户登录后，QQ 在线和只读接口验收通过，未主动发送真实消息测试。

登录后复验通过：SnowLuma 在线状态正常，登录信息与配置一致，AstrBot 收到一条已建立的 OneBot 连接。容器运行状态和管理服务 HTTP 检查通过，检查窗口内未见 ERROR 或 Traceback。媒体功能仍待端到端验收。

- SnowLuma 使用已导入的镜像，启动时使用 `docker compose up -d --pull never`。
- Compose 让两个服务在共享网络通信，SnowLuma 只读挂载 AstrBot 数据目录以读取媒体文件。
- SnowLuma 通过 OneBot 反向 WebSocket 连接 AstrBot。连接端点及凭据保存在服务原地配置中。
- AstrBot 原适配器 ID、令牌及整个 `cmd_config.json` 均未改变，容器未重启。保留现有会话、插件、记忆及授权配置。
- `napcat` 已停止，运行时重启策略为 `no`；`astrbot.yml` 中也设置 `restart: 'no'` 并加入 `legacy-napcat` profile，防止普通 Compose 启动重新启用。原容器、配置、QQ 数据均保留。

迁移备份包括 Compose 文件、两个协议端的配置、AstrBot 配置及旧容器重启状态。实际恢复入口见受限运维记录。

回退协议端前，确认 Compose 文件是否有后续改动。先停止 SnowLuma 并关闭其自动重启，再恢复经核对的 Compose 配置，最后恢复 NapCat 的重启策略并启动它。回退协议端沿用当前聊天数据库。

参考：[SnowLuma 对接](https://snowluma.github.io/zh/docs/guide/connect-bot)、[SnowLuma 配置](https://snowluma.github.io/zh/docs/guide/configuration)、[AstrBot OneBot](https://docs.astrbot.app/en/platform/aiocqhttp.html)、[NapCat 接入](https://doc.napneko.icu/use/integration)。

## 2026-10-28 主动插话阈值发布

按用户要求，bot_quiet_seconds 由 60 改为 15，unsolicited_gap_seconds 由 120 改为 30；core 最小值/schema 默认值同步。interject 改为兴趣≥0.6、价值≥0.45、打扰≤0.4；followup/idle 评分及其他控制不变。兴趣计算与机制见 [群参与说明](../features/GROUP_PARTICIPATION.md)。

发布来源：基于 `5cc888b` 的 `fix/participation-thresholds` 工作区修改，尚未提交。65 项离线测试通过；已部署代码与正式配置在临时数据库上验证冷却和评分边界通过。备份目录：`<对应的 participation-thresholds 备份目录>/`，含 core.py、social.py、schema 及插件配置。AstrBot 已重启。回滚仅恢复这三个插件文件和配置中的两个冷却字段，再重启；不恢复数据库，不覆盖后续无关配置变化。未向 QQ 发送验证消息。

部署 core.py SHA256 `789302b28d75b89f41d76f049b543b43480aba86d6fc2288a1a265e0958c1f1c`；social.py SHA256 `61c979a9f92656a57e61ee17708b9cbee60af7ef129801ec7a5b661c9b71a473`。

部署后连接检查：NapCat 在 10:39:02（早于本次 10:39:50 部署）记录 KickedOffLine，账号登录失效；截至 10:40:55 未见 OneBot 重连。需要重新登录 QQ 才能恢复真实收发，不能将本次代码验证视为在线群聊验收。

10:43:18 OneBot 已重连（用户完成重新登录）；10:43:44 核对 companion 开启、dry_run=false、冷却为 15/30 秒。重连后暂未观察到新的主动参与判断，待自然群聊验证。

## 2026-10-28 白名单同步发布

基于 `07f51335f077cfc2415a6317f034e5168873915f` 的工作区修改，`python3 -m unittest discover -s tests -v` 共 63 项通过，`git diff --check` 通过。线上代码读取正式配置与只读会话状态验证：已授权的群允许、未列出的群拒绝；未发送测试消息。备份：`<对应的 companion-whitelist 备份目录>/`，含 main.py、schema 和插件配置；回滚只恢复这些文件并重启，不恢复数据库。部署 main.py SHA256：`df46193883c5a3ed790a5d6ac0b1fe8dba937fe23b7aa985f5bbbce0e6f32ea5`。公开资料授权仍由 `public_profile_sessions` 单独控制。
