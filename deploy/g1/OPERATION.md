# G1 正式部署：SONIC 原生 protocol v4 + Revo2

正式入口是 `md_wla_robot_session.py`，控制器位于 `assets/native-controller/`，本地参考模型位于
`assets/sonic/`。控制器使用 SONIC 自己的 `--input-type zmq` 与 protocol v4 token 输入，
不再有 `sonic_thor` 这类自造输入类型。权威说明见
[控制器说明](../../docs/md_wla_native_v4_controller.md)。

## 启动身体和双手

机器人终端（前台交互式终端，Python 3.8 即可）：

```bash
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/md_wla_robot_session.py --enable-hands
```

入口检查相机帧、控制器资产结构与独占状态，启动手部代理提供实测反馈，再进入身体控制器。
按 `]` 让控制器 ramp 到默认站姿并进入 CONTROL；确认机器人站稳。

Thor 终端：

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
bash tools/md_wla_thor_live.sh '<本次任务指令>'
```

默认持续运行（`--duration-s 0`）。等 Thor 打印 `BODY_STREAM_PUBLISHING`，在机器人终端按一次
`[`，把 decoder 的 token 来源切换成 Thor 的 v4 token。过早按键不会排队，拒绝后需重新按。

手部：身体心跳 `enabled` 之后，在 **Thor 终端**逐行输入 `arm`，确认已被代理接受，再输入
`enable`。或者加 `--auto-hand-sequence` 由入口按代理确认的模式自动推进。

要在没有 Thor 动作的情况下测双手，Thor 侧追加 `--enable-at-measured-hold`：`enable` 的目标取
代理反馈里的当前实测归一化位置，不产生动作。

## 运行及停止语义

| 条件 | 身体 | 双手 |
| --- | --- | --- |
| 尚未按 `[` | 本地静止参考闭环（encoder + decoder） | 可 arm/enable（心跳 enabled 后） |
| 有当前 Thor token | 用 token 驱动 decoder | 跟随同一计划行目标 |
| token 超过 `--token-max-age-ms`（默认 500 ms） | 3 秒混合回本地静止参考 | 保持最后一个已发布目标 |
| Thor 定时时长结束、`done`、Ctrl+C | 回本地，身体进程继续 | 保持或 disarm（见下） |
| Thor 控制台 `STOP` | **不停**，仅停止发布 | 租约到期后 disarm |
| 机器人 `o/O` | 粘滞软件停止 | disarm |
| 机器人 Ctrl+C | 停止并退出控制器与本会话手部代理 | 关闭代理 |

**没有总时长限制，没有 60 秒验证窗口，没有断流停机。** 缺 token 只意味着身体继续用本地
静止参考闭环站立。

`--token-max-age-ms` 是"一个 token 还能用多久"，不是会话寿命；它不限制运行时间。

## 手部动作的前提

手部代理要求身体心跳为 `enabled`，而控制器只在**有一次成功 DDS 写入且写入时间在 150 ms 内**
时发 `enabled`。这次写入可以来自 Thor token，也可以来自本地站立闭环——所以站立完成后就能
测双手，不需要先跑 Thor 动作。

`enabled` 只证明"写入成功且新鲜"，不证明关节到位，也不是执行器确认。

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
二进制 `a47055f5…`、5,772,176 字节。记录见 `evidence/native-v4/ACCEPTANCE.md`。

**尚未验证**：双手实际动作、断流回退到本地静止参考、`o`/`O` 停止、长时间运行、
跨机器人迁移。这些需要单独验收。

控制器二进制必须在机器人上编译（GCC9/CUDA11.4/TensorRT8.5），本工作站无法编译 aarch64。
重建后用 `install-native-v4.sh <构建目录>` 安装：它会校验 RUNPATH、库解析、build-info
与引擎加载，全部通过才做原子替换，并把旧控制器保留为可回滚的备份。
