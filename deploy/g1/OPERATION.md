# G1 正式部署：SONIC 原生 protocol v4 + Revo2

> **旧存档操作说明，不适用于当前统一手部执行器。** 本存档的入口和 runtime
> 尚未重新发布为统一版本；本文只给出迁移完成后的当前入口形态，不授权直接运行存档载荷。
> 不要将存档 tools 与新版 runtime 混用。新入口、常驻 reuse 和独立选源见
> [当前手部说明](../../docs/md_wla_revo2_hand_control.md)，恢复包迁移边界见
> [存档说明](README.md)。原二进制、源码 bundle 与历史证据保持原样。

正式入口是 `md_wla_robot_session.py`，控制器位于 `assets/native-controller/`，本地参考模型位于
`assets/sonic/`。控制器使用 SONIC 自己的 `--input-type zmq` 与 protocol v4 token 输入，
不再有 `sonic_thor` 这类自造输入类型。权威说明见
[控制器说明](../../docs/md_wla_native_v4_controller.md)。

## 当前统一手部链路

本存档尚未重新发布为统一 runtime，因此不要从本目录直接执行下列流程。完成新版恢复并验证后，
机器人侧使用保留的同名入口和常驻服务：

```bash
systemctl --user start revo2-physical-agent.service
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/md_wla_robot_session.py --enable-hands --hand-mode reuse \
  --thor-address '<Thor数据面IPv4>'
```

默认 `reuse` 先用 `md_wla_hand_health.py` 检查常驻执行器 capabilities 与连续新鲜实测，再启动
唯一 policy source。`none` 是 deprecated 的 `reuse` 别名；`agent` 创建临时执行器 child；
`disabled` 才是纯身体。system/user service 与临时 agent 共享独占锁，只能存在一个执行器。
切换 policy/glove source 时只停止旧 source、启动新 source，不停止执行器或关闭 USB。

Thor 仍使用现有同名 launcher：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
bash tools/md_wla_thor_live.sh '<本次任务指令>'
```

按 `]` 让身体 ramp 到默认站姿；确认站稳后，按需用 `[` 把**身体** token 来源交给 Thor。
这两个按键和身体 heartbeat 都不授权手部。显式 `--permit-hand-actuation` 后，新鲜手部计划行
直接单发给 policy source，不需要 `arm → enable` 或自动序列。执行器反馈只用于 health 与诊断。

## 运行及停止语义

> **版本边界：下表保留旧存档语义。** 新源码生成的 native_v4 已取消身体 token 年龄自动回退：
> `[` 后收到新 token，即使 Thor 停发也继续使用最后 token；这不是固定关节姿态。
> `p/P` 仍禁止 Thor token、保持实测手臂、腿腰使用本地策略；再次 `[` 必须等待按键后的新 token。
> 新构建报告 `token_timeout_supported=false`；旧 `--token-max-age-ms` 仅兼容解析并提示忽略。
> 旧二进制仍使用原超时，单独更新 Python 或本文不会改变其行为。手部 200 ms 租约不变。
> 本存档二进制没有随此次源码修改重新构建或部署，当前设计见[控制器说明](../../docs/md_wla_native_v4_controller.md)。

| 条件 | 身体 | 双手 |
| --- | --- | --- |
| 尚未按 `[` | 本地静止参考闭环（encoder + decoder） | 可接收显式 permit 下的新鲜目标 |
| 有当前 Thor token | 用 token 驱动 decoder | 每个新计划行单发一次 |
| token 超过 `--token-max-age-ms`（默认 500 ms） | 3 秒混合回本地静止参考 | 不续发旧目标；200 ms 无新有效命令后 cancel + SDK stop |
| Thor 定时时长结束、`done`、Ctrl+C | 回本地，身体进程继续 | source 停止并清缓存 |
| 显式手部 `hold` / `stop` | 不改变身体控制语义 | 按当前发送端保持/停止语义处理 |
| 机器人 `o/O` | 粘滞软件停止 | 不能把它当作手部硬件急停证明 |
| 机器人 Ctrl+C | 停止并退出身体会话及本次 source | 常驻执行器继续持有 USB 并发布反馈 |

**没有总时长限制，没有 60 秒验证窗口，没有断流停机。** 缺 token 只意味着身体继续用本地
静止参考闭环站立。`--token-max-age-ms` 是一个身体 token 的有效期，不是会话寿命。
手部 200 ms 从本机执行器收到并出队有效命令后起算；到期启动 cancel 并等待有界 SDK stop，
不保证硬件已在 200 ms 内停止或保持，不发送零目标，也不关闭串口。整机停止仍依赖机器人本地
停止流程与硬件急停。

## 无动作检查

```bash
# 机器人：相机、手部代理 argv、完整 native argv；不启动任何进程
python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run

# 机器人：仅加载 encoder/decoder 和 CUDA graph；不构造控制器
assets/native-controller/g1_deploy_onnx_ref --local-policy-engine-check \
  assets/sonic/model_decoder.onnx assets/sonic/model_encoder.onnx

# 机器人（aarch64）：二进制身份自检
assets/native-controller/g1_deploy_onnx_ref --md-wla-build-info
```

## 存档与迁移

工作站完整归档位于 `/home/sia_luo/Project/md_wla_brainco/deploy/g1/`，说明见该目录 `README.md`。
包含正式 ELF 及随包共享库、ONNX/TRT、参考动作、脚本、运行时快照、手部源码 bundle、
构建源码覆盖包、r17d 冻结证据和恢复工具。**不含摘要清单**：恢复与运行都只做结构检查。

迁移需核对 `deploy/site.json` 中的 IP、DDS 网卡、左右串口拓扑/硬件身份和相机序列号。
目标要求匹配 ARM64、系统库与 JetPack/TensorRT；其他 GPU 上应从 ONNX 重建引擎。

## 回退

改造前的链路（`--input-type sonic_thor` + 租约 guard + 远端 STOP）保存在
`snapshots/pre-native-v4-20261021/`。回退必须**成对**替换 `assets/native-controller/` 与
`tools/`，因为二进制与入口的参数名是成对的。步骤见该快照的 `README.md`。

## 验证边界

**已验收（2026-10-21，release `native-v4`）**：在机器人上编译，`[` 之后 Thor protocol-v4
token 被正常消费、机器人被成功驱动。发布名 `md_wla-g1-controller-native-v4`，
二进制 `a47055f5…`、5,772,176 字节。记录已移至仓库外本地归档，索引见 `../../docs/archive_index.md`。

**尚未验证**：双手实际动作、断流回退到本地静止参考、`o`/`O` 停止、长时间运行、
跨机器人迁移。这些需要单独验收。

控制器二进制必须在机器人上编译（GCC9/CUDA11.4/TensorRT8.5），本工作站无法编译 aarch64。
重建后用 `install-native-v4.sh <构建目录>` 安装：它会校验 RUNPATH、库解析、build-info
与引擎加载，全部通过才做原子替换，并把旧控制器保留为可回滚的备份。
