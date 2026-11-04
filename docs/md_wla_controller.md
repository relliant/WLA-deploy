# G1 正式部署：SONIC + Thor + Revo2

> **已被取代（2026-10-21）。** 本文描述的 300 ms 行容差 / 1000 ms 传输超时 / 末行保持
> 属于租约 guard 版本，已不在运行链路上。当前控制器用 SONIC 原生 `--input-type zmq` 与
> protocol v4 token，缺 token 即回本地静止参考闭环，且没有远端 STOP。
> 权威说明见 [正式控制器：SONIC 原生 protocol v4](md_wla_native_v4_controller.md)。
> 本文保留为历史记录。其中 session-owned hand child、launcher `--thor-address` / body run id、
> arm/hold/heartbeat 与旧 transport timeout 说明也已废弃；当前通用手部执行器与独立来源见
> [Revo2 手部命令链](md_wla_revo2_hand_control.md)。

正式入口为 `md_wla_robot_session.py`，控制器位于 `assets/native-controller/`，本地模型位于
`assets/sonic/`。构建版本和文件身份见 manifest，不再通过目录日期或 r 后缀选择日常版本。
`r17d` 是原始站立验收基线身份，其冻结包保留；新控制器的 Thor 动作和双手仍需现场验收。

## 启动身体和双手

机器人终端（前台交互式终端，当前机器使用 Python 3.8 即可）：

```bash
cd /home/unitree/lsy/md_wla_deploy
python3 -B tools/md_wla_robot_session.py --enable-hands
```

入口检查相机帧、控制器资产和独占状态，启动手部代理提供实测反馈，再进入身体控制器。
按 `]` 启动 SONIC 本地站立；确认机器人站稳且初始混合完成。没有 Thor 动作也能持续站立。
不用双手动作时去掉 `--enable-hands`；手部代理仍为模型提供真实反馈。

Thor 终端：

```bash
bash /home/nvidia/lsy/md_wla_depoly/g1_brainco/tools/md_wla_thor_live.sh \
  '<本次任务指令>'
```

默认持续运行，短入口已指定当前 Revo2 bundle、身体和手部动作许可。显式定时例如：

```bash
bash /home/nvidia/lsy/md_wla_depoly/g1_brainco/tools/md_wla_thor_live.sh \
  '<本次任务指令>' 300
```

等 Thor 打印 `BODY_STREAM_PUBLISHING`，机器人接收日志显示 `row_current=1`，在机器人终端按一次
`[`，切换到 Thor 的 v4 motion token，旁路 encoder，直接使用 decoder 关节目标；不再附加
Thor 接管的 3 秒关节目标混合。日志应出现 `token_source=external_v4 joint_target_blend=none`。
过早按键不会排队，拒绝后需重新按。身体实际写入一条仍有效的模型目标后，手部才具备使能条件。
先确认身体动作稳定，再在 **Thor 终端**逐行输入：

```text
arm
enable
```

先确认 `arm` 已被代理接受，再输入 `enable`。拒绝信息会显示当前状态。手部目标与身体来自同一
模型计划行；不发零目标冒充缺失反馈。`--hand-backend none` 仅关闭 SONIC 自带手后端，Revo2
由独立代理执行，不表示 `--enable-hands` 无效。

当前数据面默认使用直连网线：Thor `192.168.123.222`，G1 `192.168.123.164`。两端均从各自部署根目录
的 `deploy/site.json` 读取地址，显式命令行参数优先；没有配置文件时才使用旧 Wi-Fi 地址。
SSH 管理地址与数据面地址独立，工作站可经 `mondo-thor` 跳转至 `unitree@192.168.123.164`。
换数据面时：机器人使用
`--thor-address <地址>`；Thor 短入口在指令后追加 `--thor-address <地址> --robot-address <地址>`。
policy 手部代理仍必须使用与身体控制心跳一致的 body run id。

## 运行及停止语义

| 条件 | 身体 | 双手 |
| --- | --- | --- |
| 尚未首次交权 | SONIC 本地静止参考闭环 | 不使能 |
| Thor 普通缺行、断流或末行保持期限到期 | 切回 SONIC encoder + decoder 闭环，不混合固定关节目标 | 撤销模型许可并 disarm |
| 新鲜 Thor 行恢复 | 有新鲜本地输出后自动切回 Thor token，不附加关节目标混合 | 重新输入 `arm`、`enable` |
| Thor 定时时长结束、`done` 或 Ctrl+C | 回 SONIC，身体进程继续 | disarm |
| Thor 控制台 `STOP` / `stop` | 明确停止，机器人锁定故障 | disarm |
| 机器人 `o/O` | 明确停止，观测保留，不自动重使能 | disarm |
| 机器人 Ctrl+C | 停止并退出控制器与本会话手部代理 | 关闭代理 |

SONIC 保持静止参考时仍执行平衡修正；不是冻结上一条 Thor token 或固定关节 PD。
首次站立初始化仍保留冻结基线的流程；首次接管 Thor 后，decoder 的动作历史使用上一轮原始
策略输出（policy 顺序），包括回 SONIC 后的推理，不再由异步 SDK 写入的关节目标反算。
Thor 接管和回 SONIC 都只切换 token 来源，直接执行 decoder 输出。回退不再加入三秒固定关节
目标混合；该混合会削弱实时平衡修正。原始首次站立初始化仍保留三秒混合。新有效计划在 decoder
推理期间到达时，丢弃被替换计划的结果，下一周期处理新行，不因此回退；没有有效行才回 SONIC。
仍使用原来的 150 ms 传感器/命令新鲜度检查，不给旧输出换新 ticket。
正式入口仍是 `sonic_thor`，接收带租约的 v4 `wla_pose`，保留缺流回退和 STOP；不是直接换成
无租约的原生 `zmq` 启动参数。Revo2 双手继续走独立代理，不使用 v4 的 Dex3 七关节字段。
传感器失效、电机写入失败、非法报文和时钟倒退仍是故障，不作为普通断流恢复。
软件 STOP 是 best effort 报文；链路完全断开时无法保证送达，接收端会按缺流回 SONIC。
硬件急停仍是独立操作。

本轮联调经操作者确认：普通动作行迟到容差为 **300 ms**，传输超时为 **1000 ms**。
一秒计划执行到末行后，发布器可继续发送该行最多 **1000 ms**，身体用该 token 继续闭环控制、
双手保持同一行目标；新计划到达立即替换。到原计划起点后 **2 秒**（接收端还扣除时钟不确定度）
必须失效，传输超时或时钟失效也会提前终止。仍无新动作时回 SONIC 并撤销手部许可。
这项末行保持不是新模型预测，也不延长普通行的执行期限。观测默认 500 ms，双手命令和身体
使能心跳各保持原 200 ms 租约。保留原始 30 Hz/一秒模型输出和 anchor，不接纳晚于原一秒窗口
才返回的推理结果；只有已及时接纳的计划可使用末行保持。

控制器无 60 秒总期限，Thor 动作模式 `--duration-s 0` 表示持续运行，正值表示正常结束时间。
每份时钟映射仍最多有效 120 秒；发布器约 60 秒启动一次后台实测更新。更新后使用新映射和
新观测历史，不给旧计划续期。切换期间可能短暂回 SONIC，双手需重新 `arm`、`enable`。
更新失败会重试；旧映射到期后停止模型发布，直到新实测映射有效。此行为不会重新使能已故障的身体。

## 无动作检查

```bash
# G1：被动检查相机，校验正式资产和完整 native argv，不打开手部串口
python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run

# G1：仅加载 encoder/decoder 和 CUDA graph；不构造控制器
assets/native-controller/g1_deploy_onnx_ref --local-policy-engine-check \
  assets/sonic/model_decoder.onnx assets/sonic/model_encoder.onnx
```

## 存档与迁移

工作站完整归档位于 `/home/sia_luo/Project/md_wla_brainco/deploy/g1/`，说明见该目录 `README.md`。
包含正式 ELF 及随包共享库、ONNX/TRT、参考动作、脚本、运行时快照、手部精确 Git bundle、
构建源码覆盖包、r17d 冻结证据、校验清单和恢复工具。Thor 模型以 bundle ID、训练来源与
backbone revision 记录，G1 包不重复携带 Thor 大模型权重。

迁移需核对 `deploy/site.json` 中的 IP、DDS 网卡、左右串口拓扑/硬件身份和相机序列号。
恢复目标要求匹配 ARM64、系统库与 JetPack/TensorRT；其他 GPU 上应从 ONNX 重建引擎后更新
部署 manifest 中相应引擎哈希。不能把当前 TRT 引擎宣称为任意机器人均可直接运行。

## 验证边界

2026-10-21 较早一轮现场复测未通过：操作者报告按 `[` 后仍向后倾。已核对当时实际运行的是
`native_v4_direct` 二进制；日志记录 15 次 Thor 推理后返回 SONIC，后续以
`md_wla_command_buffer_stale` 锁定停止。尚不能区分后倾发生于直接 Thor 输出还是回退过渡。
同次测试中内核报告 USB 主控制器 `HC died`，无线网卡及手部串口被移除。
有线访问 `ssh -J mondo-agx unitree@192.168.123.164` 已验证可用。操作者重启后，有线、无线和 USB
设备均恢复，但内核又出现相机断开重连。后倾的实机根因仍未确定。
故障原始记录原存于归档 `evidence/backtilt-20261021/`（已清理），软件测试通过不代表本次实机动作通过。

后续修正已复现并处理“新计划替换导致错误回退”，同时移除回退 SONIC 的固定目标混合。
验证记录原存于 `evidence/feedback-continuity/`（已清理）：270 项测试、真实报文在假设延迟下的接收回放和 ARM64
编译、argv 校验和引擎加载。相机服务在重启后 14:44:09 连续五次取帧超时退出；操作者于
15:05:40 恢复服务，随后实际图像帧及完整启动 dry-run 已通过。报文回放使用模拟 decoder，
不证明模型动作或机器人平衡正确。

15:10 开始的后续实机复测中，操作者反馈没有后倾，但中途动作跳变。停止后的历史记录显示，
约 4.96 秒内有 8 次因动作行失效返回 SONIC，7 次自动恢复；最大的若干 decoder 输出变化与这些
源切换对齐。Wi-Fi 上一条动作帧首次使用时距发送已约 300 ms。关闭 G1 无线省电后，平均 ping
从 94.6 ms 降至 26.9 ms，但无动作 50 Hz TCP 复测仍出现 9 次超过 300 ms 的接收空窗。
这确认了链路抖动触发回退的路径，不证明所有动作跳变只有这一原因。

现场随后接通 Thor 与 G1 网线，已将两端默认数据面切到上述有线地址。30 秒、1500 帧并行对比中，
有线最大接收间隔 20.4 ms；同轮 Wi-Fi 最大 86.0 ms，说明无线延迟随时段变化。本轮保留原生 v4
decoder 路径及 300/1000/1000 ms 时间设置，没有增加关节目标混合。此次还发生左手 ttyUSB0 的
USB `-32` 错误，操作者已重新固定连接；空闲时无新内核错误尚不能证明串口实测已恢复。
下一轮先保持手部未 arm/enable，核对手部代理反馈正常及身体动作连续性，再验收双手。
本次诊断、配置和无动作测试证据原存于 `evidence/jump-20261021/`（已清理）；有线下实机连续性仍待现场复测。

源切换日志含单调时钟时间和明确原因；`discarded_results` 统计因有效新行替换而丢弃的旧推理结果。
按 `o/O` 停止或正常退出后，本次实验目录的 `native-logs/motion-stop-history.json` 保存最近最多
1000 条状态（50 Hz 时约 20 秒），包括 IMU、关节位置/速度、上一轮策略输出、token 和来源。
`thor/<plan_seq>/<row>/<frame>` 可与发送端记录对齐。文件只在运动已停止或线程退出后写入，
不增加控制循环磁盘 I/O；突然断电/强杀可能无法保存。策略输出记录不是 SDK 接受或执行确认。
如果再次出现倾斜，现场先停止，再保留此文件和 `controller.log`，无需继续运动等待日志。

本次完成编译、真实 guard/源切换回归、超过 120 秒并经历多次时钟更新的模拟发布器测试、
目标机完整 dry-run、两引擎加载及 Thor 录制输入推理。期间没有启动身体控制器或手部代理，
没有发布实机动作；身体交权、回退和双手实际动作由现场操作者按上述顺序验收。
