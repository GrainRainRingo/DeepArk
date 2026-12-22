# 当前运行与运维

## 当前生产

截至 2026-12-22 PR #19 发布复验，AstrBot 与 SnowLuma 运行中。SnowLuma 通过 OneBot 反向 WebSocket 接入 AstrBot，并只读挂载 AstrBot 的共享数据用于媒体。旧 NapCat 容器停用。

- AstrBot 4.29.3。companion v0.6.1 在 `70bf726` 基础上更新了 `social.py`（`8980758`，PR #19），主动插话要求 `interruption ≤ 0.25`。游戏资料插件 v0.1.1 沿用 `70bf726`（PR #17），话题插件 v0.2.0 沿用 `f37fece`（PR #14）。
- 已启用 DeepSeek 网页搜索。companion 保持 `ecosystem_tool_guard=true`，普通成员工具名单为 `recall_long_term_memory`、`memorize_long_term_memory`、`deepark_game_lookup` 和 `web_search_deepseek`。网页抓取未加入名单，管理员社交工具权限未变。搜索可产生服务商费用。未通过真实搜索验证密钥和额度。
- [游戏资料查询](features/GAME_KNOWLEDGE.md) 对两个群启用，每 6 小时检查更新。当本轮游戏查询和网页搜索工具均可用时，模型可在本地无匹配或资料过期时联网核实。是否发起搜索由模型决定，网页结果不写入游戏数据库。
- companion 从本轮请求移除已停用的内置 DeepSeek 搜索工具。启用时，companion 在调用前丢弃 `ori_question` 参数。服务商仍会收到模型生成的 `query`，其中的个人信息不会自动删除。
- 引用群聊历史时保留当轮已授权工具。带话题历史的请求在 `skills_like` 模式下首次就提供完整工具参数定义。运行中的后台代理若在发送时发现会话或来源工具撤权，同一原始请求最多可向原会话尝试一次纯文字发送，内容可能包含撤权前可见的信息。重置、清除历史、主动取消或权限读取失败时禁止这次发送。
- companion 群参与和话题插件均启用。companion 每次检查会话有效配置的 `platform_settings.id_whitelist` 和插件开关。即使 AstrBot 白名单总开关关闭，也需要显式群条目。空列表拒绝所有群。话题文字分类已配置，图片话题识别的 `image_provider_id` 为空。
- QQ +1 自动跟随 AstrBot 当前有效的 QQ 群授权。生产 `qq_plus_one_sessions` 设为 `["*"]`，发布时涵盖两个群，全天按独立的 180 秒冷却跟发。
- LivingMemory 管理普通长期记忆。companion 管理本人授权的公开资料及群聊参与节奏。分别见 [群聊参与](features/GROUP_PARTICIPATION.md)、[话题上下文](features/TOPIC_CONTEXT.md)和[分层记忆](features/LAYERED_MEMORY.md)。

具体环境和历史证据见受限运维记录及[发布流水](history/RELEASES.md)。部署了新版本后，发布人更新本节的核对日期、版本和影响实际行为的开关。

## 连接与配置

SSH 目标、生产根目录、操作账号、端口及备份位置以团队受限运维记录为准。在本机 `~/.ssh/config` 定义 SSH 别名。在 DeepArk 检出根目录的 `.env.local` 写入 `PRODUCTION_SSH_HOST=your-ssh-alias`，将示例值替换为自己的 SSH 别名。`.env.local` 已由 Git 忽略，供当前检出使用。`AGENTS.local.md` 记录受限运维记录入口和本机说明。

- 三个自研插件在 AstrBot 数据目录的 `plugins/` 下，目录分别为 `astrbot_plugin_deepark_companion`、`astrbot_plugin_deepark_topic_context` 和 `astrbot_plugin_deepark_game_knowledge`。
- 插件配置在 AstrBot 数据目录的 `config/` 下，生产服务配置由发布人按受限记录定位。
- 人工评估脚本的环境变量按次传入，见[脚本清单](SCRIPT_INVENTORY.md)。依赖环境变量的工具读取进程环境。若将来统一维护工具环境文件，由操作人显式加载并导出变量。

## 只读核对

在 DeepArk 检出根目录执行以下命令。子 Shell 只为本次检查加载你维护的 `.env.local`。示例适用于需要 `sudo` 的 Docker 环境，实际权限以受限记录为准。

```sh
(
  . ./.env.local || exit 1
  ssh "${PRODUCTION_SSH_HOST:?设置生产 SSH 目标}" 'sudo -n docker ps --format "{{.Names}}\t{{.Image}}\t{{.Status}}"'
  ssh "${PRODUCTION_SSH_HOST:?设置生产 SSH 目标}" 'sudo -n docker inspect astrbot --format "{{.Image}}"'
)
```

检查结果对外记录必要字段、校验值和脱敏计数。原始配置、完整 Docker inspect 和聊天日志留在受限环境。

## 发布

当前由发布人按[开发流程](../CONTRIBUTING.md)人工协调。

1. 确认维护窗口和唯一操作人，核对目标提交已合并到 `main`。
2. 对照线上文件、插件配置及会话权限，记录变更范围、测试命令和实际结果。
3. 将受影响文件备份到服务器受限目录，核对回滚入口。需要一致性数据库快照时，安排停写或使用 SQLite backup。
4. 执行本轮授权的操作。插件发布通常只需重启 AstrBot，协议端重启按本次发布范围决定。
5. 验证容器、插件加载、OneBot 和必要的会话配置。真实 QQ 验收按[测试说明](TESTING.md)另行约定。
6. 核对实际部署的文件哈希，更新当前生产，并把结果追加到[发布流水](history/RELEASES.md)。具体备份路径随发布记录编号存入受限运维记录。

## 回滚

先核对当前线上版本、恢复目标、后续配置变化与备份校验值。代码及配置按本次恢复计划回退，期间产生的聊天、记忆和额度状态按原数据目录保留。数据库整库恢复单独评估数据丢失范围和迁移方案。历史脚本使用前先检查其路径、假设和副作用。

早期部署的历史信息见[历史运维](history/HISTORICAL_OPERATIONS.md)。后续部署工具的规划见[目录整理与重构计划](plans/2026-10-28-repository-layout.md)。
