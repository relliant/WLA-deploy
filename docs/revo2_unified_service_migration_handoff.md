# 跨仓库交接：迁移到 Revo2 统一手部服务

更新时间：2026-11-04。读者：负责迁移其他仓库的 agent / 开发者。

## 1. 任务与授权边界

目标：将目标仓库内仍依赖旧 glove/policy 代理模式、身体联锁或旧恢复载荷的**活动使用路径**迁移到统一手部执行器。不是全局替换服务名称，也不是删光所有历史字符串。

默认仅允许：读取目标仓库、修改代码/文档/测试、离线构建、无硬件测试。

**本交接文档不是实机操作授权。** 未获得该次任务的明确授权，不得：
- SSH 到机器人或其他主机、部署文件、安装/启停/reload/enable 服务；
- 打开串口、运行真实 SDK、启动控制源或发送动作目标；
- USB reset、拔插设备、修改驱动、重启机器人；
- 提交或推送、覆盖现有恢复包、删除已有未提交工作。

其他会话曾获部署授权，不代表当前 agent 获得授权。遇到 sudo 限制不要绕过或索要密码。

## 2. 权威参考与当前事实

参考仓库工作站路径：`/home/sia_luo/Project/md_wla_brainco`。本文相对链接均以本文件所在的 `docs/` 为基准；在其他仓库中请访问上述仓库，不要假定相对路径相同。

| 参考 | 用途 |
| --- | --- |
| [README](../README.md) | 当前日常启动流程和操作警告 |
| [launcher](../scripts/revo2_physical_agent_launcher.py) | 唯一设备所有者入口、runtime 能力门槛和独占锁 |
| [source relay](../scripts/md_wla_hand_source.py) | 独立选源、严格命令校验、会话及停止屏障 |
| [health probe](../scripts/md_wla_hand_health.py) | 不打开串口的反馈健康检查 |
| [sender](../scripts/md_wla_revo2_live.py) | 新鲜目标单发、过期取消、显式许可 |
| [session](../scripts/md_wla_robot_session.py) | 常驻复用与 relay 生命周期 |
| [runtime generator](../src/md_wla_deploy_kit/revo2_unified_executor.py) | 固定基线生成真正的统一 runtime |
| [runtime patch](../src/md_wla_deploy_kit/revo2_unified_executor.patch) | 状态机、协议和执行语义变更 |
| [sync manifest](../src/md_wla_deploy_kit/sync_deployment.py) | robot / Thor 工具依赖和来源回执 |
| [recovery tool](../src/md_wla_deploy_kit/unified_recovery.py) | 离线配套构建、校验和新目录恢复 |
| [安装回执](../deploy/revo2-unified-installed-20261103-qxrn5153.json) | 本次现场安装与首次失败、后续健康结果 |

已知现场状态（是历史验证事实，不是实时在线检查）：
- G1 根：`/home/unitree/lsy/md_wla_deploy`。
- Thor 根：`/home/nvidia/lsy/md_wla_depoly/g1_brainco`，`depoly` 是实际拼写。
- 现场采用**系统级** `revo2-physical-agent.service`，不是用户级服务。
- 旧 glove override 已迁出，实际启动不带 source/body 参数，`Restart=no`。
- 用户提供过健康结果 `healthy=true`，agent boot ID `0afa93ce-72ee-4d7d-902c-987cb0f7e69c`。不能将该 boot ID 固定为未来运行身份。
- 后续仓库清理没有再次同步板端；不要把本地 HEAD/工作树当作已安装版本。
- 没有据此验收实际手部动作、任务效果或物理停止时间。

## 3. 新架构：名字不变，职责改变

```text
Thor / AGX 上游命令发布者（显式选定一个）
    -> G1 md_wla_hand_source.py（独立 relay）
    -> G1 tcp://127.0.0.1:5560
    -> 常驻统一 physical executor
    -> worker / SDK / USB

反馈：5561；触觉：5562。
身体状态 5557 不再是手部执行器的依赖。
```

- 服务仍名为 `revo2-physical-agent.service`；launcher 仍名为 `revo2_physical_agent_launcher.py`。
- 底层不识别 glove/policy 的控制权，不依赖身体 heartbeat、body run ID 或 arm 握手。
- `glove`、`policy`、`manual_test` 仍可作为上层 source 标签；不要误删独立选源功能。
- 执行器唯一持有设备；设备独占锁、输入校验、序号保护、租约、故障检查和 ACK 对应性必须保留。
- 切换 source 只停止旧 relay、启动新 relay，不关闭串口、不重启执行器，不自动切源或故障回退到其他输入。

### 新旧使用方式对照

| 旧行为 | 新要求 |
| --- | --- |
| launcher 传 glove/policy 或 `--command-source` | launcher 无来源模式；在 relay 显式选源 |
| executor 指向 Thor/AGX 命令地址 | executor 固定连接 G1 loopback 5560；relay 连接上游 |
| `--native-sonic-body`、body endpoint/run-ID 配对 | 从手部执行路径删除；BODY 自己的 run-ID/安全检查保留 |
| controller_id 作为命令权限 | 不发送 `controller_id`，身份是 session/seq |
| 先 arm，再等待 ACK/身体 enabled 才 enable | 新鲜合法目标直接 enable；无前置 arm |
| tick/heartbeat 不断重发旧模型目标 | 新行单发；过期停止，不伪装为新意图续租 |
| 身体会话结束同时关闭常驻串口 | 只清理会话自有 relay；常驻执行器保留 |
| systemd active 就当就绪 | 能力与连续新鲜双手反馈健康检查 |
| 只复制新 launcher/tools | 配套 runtime 与反馈 contract 一起迁移 |

## 4. 协议及停止语义：不可凭印象改写

传输沿用 ZeroMQ + MessagePack，schema 名仍为 `revo2.command.v3` / `revo2.feedback.v3`。
**schema 名相同不代表与旧严格校验器兼容。** 使用参考代码的构包与校验函数，不另写宽松 fallback。

### 命令

当前 relay 的严格顶层字段：
`schema, session_id, seq, control_frame_index, sender_monotonic_ns, lease_ms, source, mode, actuated_sides, hands`。

- `session_id` 非空，`seq` 单调；拒绝重复、回退和已退出的旧 session。
- 当前 relay 只接受双手拓扑：`actuated_sides == ["left", "right"]`。
- 每手字段为 `target, valid, source_frame_index`。
- `target` 为 6 维 SDK 归一化值 `[0,1]`；拒绝 bool、NaN、Inf、错误维度、越界和未知字段。
- enable 时两手 target 有效；停止模式仍使用完整协议结构，但 `valid=false`。不要将占位数值解释为零位动作。
- `lease_ms=200`。发送方时钟字段用于诊断，不能跨主机直接相减判新鲜度。
- `controller_id` 是非法旧字段，不得加回或为兼容而放宽底层校验。
- 外部 glove 若格式不同，在上层适配并测试；不能声称未经验证的外部生产者已兼容。

### 直接执行、取消与租约

- sender 的 `offer_row()` 校验当前新鲜行并单发 enable；重复行不重新发送。
- `tick()` 不续发缓存模型目标；过期时发一次 stop 并清缓存。
- wire `arm/hold/disarm/stop` 都是取消/清目标语义，不授予执行权限、不恢复旧缓存。
- 显式 hold 可以重复发送无目标取消包；这不是旧模型目标 heartbeat，也不保证物理保持。
- 可选人工 measured-hold 是额外显式许可的 enable 目标功能，不等于 wire hold；不得默认开启。
- 200 ms 是执行器接收/处理有效命令起算的本地租约，过期发起 cancel；**不是端到端年龄，也不是硬件已在 200 ms 内停止的保证**。
- SDK move/stop 调用仍有边界，错误/过迟 ACK 不得释放旧动作；保留每侧匹配 Cancelled ACK 的屏障。
- 非法/重复报文不能刷新有效目标租约。新 source、stop、断流不得让旧队列目标复活。

### 反馈兼容

新反馈要求以下精确能力声明：

```json
{"direct_enable": true, "source_diagnostic_only": true, "body_control_interlock": false}
```

- G1 runtime 与所有实际导入 `sonic_contract.py` 的 Thor/观测消费者必须配套更新。旧 strict validator 和新扩展双向不兼容。
- 查清真实 import 来源：checkout、site-packages、内置副本、容器、PYTHONPATH；不能只改一个没人使用的源码文件。
- G1 launcher 显式使用 checkout，要求 `UNIFIED_EXECUTOR_VERSION == 1`；不要混合更新旧 wheel 的单个 contract 文件。
- 不给旧的只读反馈 producer 伪造新能力；它不是执行器。
- health 要求同一 boot 的连续递增反馈、双手新鲜测量和无故障。disarmed 但测量新鲜可以健康；不能要求运动有效才算健康。

## 5. 目标仓库排查与替换步骤

### A. 先建立实际依赖清单

先读目标仓库本身的说明和工作树状态，保护已有改动。搜索但不要自动替换：

```text
revo2-physical-agent / revo2_physical_agent_launcher / sonic_physical_agent
command-source / expected-command-source / native-sonic-body
body-control-run-id / body_control / controller_id
auto-hand-sequence / auto_hand_sequence / arm / accepted_mode
systemctl / subprocess / ssh / source-receipt
5560 / 5561 / sonic_contract / revo2.command.v3 / revo2.feedback.v3
```

覆盖脚本、shell wrapper、service/drop-in、launch 文件、容器入口、部署工具、恢复包、CI、测试和当前操作文档。
为每个命中标记：活动消费者 / 来源 relay / BODY 独立逻辑 / 历史证据 / 生成器基线 / 负向测试。
尤其检查复制的 `tools/`、忽略目录和打包输入，避免改源码但仍发布旧副本。

### B. 迁移最小调用链

1. 固定参考版本和每个实际使用文件的哈希，记录 dirty 来源，不假装为干净 release。
2. 保持现有服务名与单一设备所有者；替换旧参数/状态机，不新增竞争执行器。
3. 将来源地址/选择移到上层 relay，保持唯一 loopback 出口和订阅/会话停止屏障。
4. 调用方直接提交新鲜目标；删除自动握手/身体授权门槛及无效 CLI/report 字段。
5. 保留上层显式动作许可，capture/preview/recorded-smoke 不发送目标。
6. session 默认 reuse：健康检查成功后启动自有 relay；退出只清理自有资源。
7. 对反馈消费者迁移严格 contract，并核对打包后的真实 import 来源。
8. 同步文档、测试和恢复链路；不能留下“当前 restore”仍还原旧代理。

批准保留的 session 模式是：`reuse` 默认、`none` 为弃用的 reuse 别名、显式临时 `agent`、纯身体 `disabled`。
不要仅因为名字像旧模式就删除这些接口；临时 agent 同样必须启动统一执行器且遵守独占。

### C. 正确处理发行物与恢复包

- 不修改被冻结的旧 source bundle 来消除 grep 命中，它可能是生成器的固定输入。
- 使用参考生成器输出完整未提交工作树及回执；`git bundle HEAD` 不含未提交补丁，不能用它冒充新 runtime。
- 输出到新目录，校验全文件清单、工具依赖、协议一致、平台/ABI 和恢复目标路径。
- 历史恢复路径应明确拒绝旧执行器恢复或成为显式历史只读入口，不能只是加一个容易忽略的警告。
- 参考候选为 [revo2-unified-20261104-v2](../deploy/recovery/revo2-unified-20261104-v2)，不是当前板端完整镜像，也不是自包含恢复工具包。
- 使用当前仓库的恢复工具与该 payload 配合；Thor contract 是待安装环境的交付物，不能声称已完成 Thor 环境恢复。
- manifest 证明完整性，不证明来源可信。恢复流程会执行打包的 Python 和显式选择的 camera Python 做 ABI/venv 准备；仅使用可信输入。
- 不运行 ARM 二进制来做工作站测试；用合成环境验证恢复和重定位。

## 6. 操作说明必须同步的变化

1. **启动带手部许可的发送器后，手部可在身体 `[` 交权前动作。**
2. 身体 `p/P`、`]`、`[`、body fault/heartbeat 不再是手部停止或授权开关。
3. 上层可显式实现整机 stop，但必须真的向身体和手部分别发停止/结束动作，不依赖隐式联锁。
4. 本仓库 Thor `STOP` 停止身体发布并尽力发送手部 stop；它不是身体 v4 的停止指令，也不是物理停止确认。
5. 常驻服务无需每日重启。现场 USB 曾出现最后 fd 关闭后重开无响应，避免无谓探测/重开，不推断驱动已修复。
6. system/user manager 二选一；当前 G1 是 system。不要在正常启动流程混入 `systemctl --user start`。
7. 数据面地址必须两端一致；管理网/浏览器地址不是自动替代值。示例数据面 Thor `192.168.123.222`、G1 `192.168.123.164`，必须按目标现场核实。
8. 手部执行器健康和模型 ready 都不代表动作已物理验收。

仅供现场操作者在另行授权后参考的只读健康命令（迁移 agent 不自动执行）：

```bash
cd /home/unitree/lsy/md_wla_deploy &&
runtime/hand/venv/bin/python -I -B tools/md_wla_hand_health.py --timeout-s 30
```

独立 relay 命令会建立动作通路，不是只读探测。它不应与已经自动管理 policy relay 的 session 同时启动。

## 7. 无硬件验收清单

- [ ] 新入口拒绝旧 runtime，命令行不再暴露 executor source/body 配对参数。
- [ ] 没有 BODY heartbeat / arm 握手时，fresh enable 在 fake worker 上可执行。
- [ ] capture、dry-run、help、print-argv 不接设备、不发布动作。
- [ ] 拒绝 bool/NaN/Inf/越界/缺字段/旧 controller_id/错误拓扑。
- [ ] 重复/乱序/退休 session 不执行、不续租；过期目标不重播。
- [ ] stop、hold、disarm、切源、断流清缓存；匹配 ACK 屏障和异常路径仍有效。
- [ ] relay 唯一 bind；无订阅者时不积压目标；重启/重订阅先经过停止屏障。
- [ ] 健康检查核对能力、boot/seq/测量时钟递增和双手新鲜度，不只看 active。
- [ ] 默认 session 退出不会杀死/重启常驻执行器；只清理自有子进程。
- [ ] robot/Thor contract 匹配；实际导入位置正确；分发工具的本地依赖齐全。
- [ ] 恢复拒绝旧载荷、缺项/篡改、平台/ABI不匹配和已存在目标。
- [ ] 模拟成功恢复后，venv 链接、cfg、shebang、activation/.pth 不指向临时目录。
- [ ] 旧基线哈希未变；当前文档没有旧启动/联锁操作，剩余旧字符串有分类说明。

可参考的测试：
- [生成器](../tests/deploy_kit/test_revo2_unified_executor.py)、[恢复](../tests/deploy_kit/test_unified_recovery.py)、[分发](../tests/deploy_kit/test_sync_deployment.py)。
- [relay](../tests/thor_ops/test_hand_source.py)、[health](../tests/thor_ops/test_hand_health.py)、[sender](../tests/thor_ops/test_revo2_sender_decoupling.py)、[设备锁](../tests/thor_ops/test_revo2_launcher_lock.py)、[session](../tests/thor_ops/test_robot_session.py)。

参考仓库最后验证：恢复/portable/generator 专项 47 passed，部署工具 187 passed / 1 skipped。
全套环境另有 4 项 GR00T 外部测试缺 `tyro`；这是已知环境缺项，不可照抄成目标仓库测试通过。
目标 agent 必须运行自己修改后的测试并如实记录结果。

## 8. 目标 agent 最终交付格式

1. 修改范围：旧使用点 → 新调用链，涉及的入口/协议/恢复/文档。
2. 兼容说明：保留的 API、删除的 CLI、各消费者 contract/import 来源。
3. 文件与构建身份：来源版本、dirty 状态、关键文件哈希、离线产物位置。
4. 测试命令与实际结果；失败、缺依赖、未测试项单列。
5. 剩余旧字符串清单及保留理由。
6. 部署状态：明确“仅仓库修改，未部署/未启停/未动作验证”，除非另获授权并实际执行。
7. 后续部署顺序、需人工决策的配置和回滚材料；不要未经授权执行。

## 9. 可直接交给其他 agent 的任务文本

> 阅读 `/home/sia_luo/Project/md_wla_brainco/docs/revo2_unified_service_migration_handoff.md`，
> 将当前目标仓库中使用旧 Revo2 手部服务的活动路径迁移到该文档描述的统一执行器。
> 先清点源码、启动入口、分发/恢复副本和协议消费者，区分历史基线与活动调用。
> 保留现有工作树修改，不机械改服务名，不删 BODY 自身安全，不放宽底层校验。
> 控制源选择上移，fresh enable 无 arm/body 前置，保留独占、停止屏障、序号与本地租约。
> 同步代码、测试和操作文档，完成无硬件验证，按交接文档第 8 节报告。
> 本次只授权本地仓库迁移和离线测试；不连接/部署机器人、不启停服务、不打开串口、
> 不启动真实控制源或发送目标、不改 USB 驱动、不提交或推送。阻塞时报告，不绕过保护。
