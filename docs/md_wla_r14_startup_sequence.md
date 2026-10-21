# r14 启动授权状态机修复（现场启动通过，站立收敛验收失败）

## 当前状态

后续修复候选 **r16c** 已完成本地授权/模型租约分离、回归、机器人编译及无设备检查，
尚未现场验收；默认入口仍为 r13。新语义和首次仅身体验证步骤见
[r16 本地授权说明](md_wla_r16_local_authority.md)。下文保留 r14/r15 失败证据，不作为新候选的启动要求。

### 2026-10-20 11:25 r15 现场尝试：写入不连续，传输超时

- 操作者仍观察到阻尼不动，未交权。机器人记录
  `experiments/native-fixed-f18a9b9175cb4e7f979c50fdbd0882b1/`，PID 7669；
  Thor 记录 `experiments/md_wla-thor-fixed-20261020T032507.327114Z-e581749f/`。
- r15 的 SDK 写入尝试 1099、接受 1099、拒绝 0；guard 跳过 3201 次，最大成功调用间隔 498 ms。
  ramp 在 wall=4240 ms 时已达 3000/3000 ms；因此这次不是 SDK 返回 false 或 ramp 从未推进。
  未取得站立确认，模型动作未交权；最终原生故障是 `md_wla_transport_timeout`，不是站立收敛超时。
- wall=4240 ms 时右踝俯仰实测 -0.691218 rad，目标与最后生成目标均为 -0.363 rad，误差 0.328218 rad。
  SDK 接受命令不等于电机执行；当前证据不能唯一确定机器人保持阻尼的底层原因。
- Thor trace 保存 676 个普通发送 tick，持续 13.672 s；发送间隔 p50=19.59 ms、p95=27.52 ms、
  max=43.26 ms，没有超过 100 ms 的发送空档。它与机器人 498 ms SDK 接受写入空档并不等价，
  尚无机器人逐包到达/拒绝日志，不能把差异全部归因于 Wi-Fi。
- 本次测钟 `uncertainty_ns=14524489`。现有普通动作行 Begin 为边界加 uncertainty，
  End 为下一边界加 20 ms slack 再减 uncertainty；相邻行存在
  `2*14.524489-20=9.048978 ms` 的不可授权空档（不含末行特殊 hold 和计划切换）。
  按映射中心值与零网络延迟复核，676 个包有 213 个在 Begin 前、65 个在 End 后；
  这是离线时间窗检查，不是机器人实际到达或拒绝计数。
  它解释了结构性的部分空档，不能单独解释全部 498 ms 间隔。
- 右手测量故障反复出现，并触发 `right_worker_recovering_no_progress` worker 替换；
  即使 `hands_sent=false`，模型输入仍依赖有效双手测量，不能用 body_only 推断手部反馈无关。
  Thor 最终因 `active plan expired before replacement` 退出；身体流停止后的观测断流也会造成
  camera_accepted/body_accepted 等年龄增大，不能仅凭 Thor 最后一条 blocking=camera 判定相机坏。
- 只读核对：身体控制器/手部代理已退出，5557/5561 无监听，CheckMode 返回空模式。
  本轮只读取日志与离线分析，没有重启控制器、串口、服务或发送动作。暂停同条件下动作复测，
  先排查链路/时间窗连续性与右手串口；不延长租约、不重打过期动作、不放宽站立门槛。

### r15 写入诊断候选准备记录（现场结果见上）

- r15 继承启动序列 revision 14 与站立保护 revision 13；新增 `write_diagnostics_revision=15`、
  `dds_write_result_checked=true`、`standing_progress_logged=true`。没有放宽站立误差、速度、
  15 秒超时、动作租约或按键交权条件。SDK 接受不等于电机接收或执行确认。
- 本地完整回归 239 passed、1 skipped（完整手部基线源码校验未提供）；真实 guard 分支已参与。
  新增检查覆盖失败写入不更新成功计数/时间、成功后失败不续期、sticky fault、写入间隔，
  以及只读 Inspect 不推进 ramp 或绕过超时。IDE lint 与 `git diff --check` 无新增问题。
- 使用同一生成候选 `/tmp/md_wla-native-20261020-r15` 完成机器人 GCC9/CUDA11.4/TensorRT8.5
  完整构建，通过 build-info 和入口 `--dry-run`；没有启动控制器、打开手部串口或发布动作。
  默认入口仍为 r13，两端启动流程不变，通过进程内显式指定 `entry.BINARY` 选择新候选。
- 机器人二进制：`/tmp/md_wla-native-20261020-r15/sonic-controller/target/release/g1_deploy_onnx_ref`，
  SHA-256 `df0da12a0f7d3ae50fd99da827b52e4d92c6dc7335933996f79a11f028bcd48e`。
  工作站候选含精确生成源码、helper 头文件、manifest、构建输入和机器人构建回执；
  机器人 `/tmp/md_wla-native-20261020-r15/build-receipt.json` 留构建结果。
  候选仍基于上述未提交工作区，不把基础 commit 当作完整源码身份。
- `[WLA stand progress]` 每秒报告 `wall_ms`、`ramp_ms`、`stable_ms`、`stand_buffered`、
  `sdk_attempts/accepted/rejected`、`guard_skipped`、`stand_write_age_ms`、`max_dds_gap_ms`、
  模式值、最大误差及速度的关节、实测/默认/最后生成目标、Kp/Kd；收敛异常强制报告最终快照。
  `last_prepared_q` 只是最后生成的目标，不声称是机器人已执行的目标。退出行包含写入计数。
  SDK 返回 false 时单独输出 `[WLA write] SDK rejected normal command` 并 fault。
- 构建后只读检查：相机有带身份元数据的帧，手部 systemd 未运行，无控制器或身体心跳，
  CheckMode 成功返回空模式。没有恢复 `ai` 模式；支撑与物理停止由现场确认。
- 新旧候选暂留供此次现场诊断和失败对照；r15 的 DDS 库仍引用其 `/tmp` 构建树，不能只保留
  二进制或提前删树。尚未做持久资产提升或清理旧候选；机器人重启后需重新确认候选存在。
  本轮未操作 NAS，未宣称远端或 NAS 清理完成。

### 2026-10-20 10:35 现场尝试

操作者在机器人旁手动启动 r14 临时候选与 Thor 身体流并按 `]`；没有模型交权。
默认入口仍为 r13，本次通过进程内显式指定 `entry.BINARY` 选择 r14，没有修改部署脚本。

- 机器人记录：`experiments/native-fixed-17fb5634bed046d2bf25d14ac5f6df83/`。
  启动按 `query → release → settle → confirm → authorize → started` 完成；两次 CheckMode 与
  一次 ReleaseMode 均返回 0，释放后的模式名为空。本次不再是 r13 的提前授权失败。
- 退出原因为 `md_wla_stand_convergence_failed` / `stand convergence timeout`，即首次站立收敛的
  15 秒期限未通过。关闭行是 `motor_startup=1 normal_command_written=1 verified_stand=0
  blended_model_written=0 handover=no`；退出码 0 只表示程序正常清理，不表示验收通过。
- Thor 记录：`experiments/md_wla-thor-fixed-20261020T023522.170078Z-44c4bb38/capture/`。
  46 个请求保存了 184 个含重叠历史的关节位置样本，没有一个样本满足全部 29 关节误差 ≤0.12 rad；
  这些样本中最小的最大关节误差为 0.23345 rad。末段样本硬件索引 10（右踝俯仰）约 -0.667 rad，
  默认目标 -0.363 rad，误差约 0.304 rad；索引 25（右肘）约 0.747 rad，目标 0.6 rad。
  这是保存下来的稀疏观测，不是完整控制 tick，也不证明每次 DDS 写入成功或机器人实际执行情况。
- 现有日志缺少 ramp 进度、失败关节、持续写入计数/间隔及关节速度诊断，尚不能唯一判定偏差来自
  物理负载、命令写入间隙、ramp 推进不足或其他控制问题；不能通过放宽门槛或直接按 `[` 绕过。
- 操作者补充：现场表现为身体进入阻尼后没有动作，而不是明确执行了站姿 ramp。
  源码与机器人 SDK 头文件核对发现：`ChannelPublisher::Write()` 返回 bool，现有候选忽略返回值，
  无条件设置 `normal_command_written` 并刷新站立/模型写入时间。因此这些旧字段只证明调用过 Write，
  甚至不能证明 SDK 返回成功，之前的“成功 DDS 写入”描述需要收窄。
  本地生成器已修正：仅 SDK 返回 true 才记录成功；false 触发 sticky `md_wla_dds_write_failed`，
  在 guard 回调释放锁后置故障，避免递归加锁。SDK 返回 true 仍不是电机接收或执行确认。
  新回归编译并运行生成的 WLA 写入代码，使用内存 publisher/guard 替身检查拒绝、成功、过期和停止；
  全部本地回归 239 passed、1 skipped。修正尚未在机器人完整构建、部署或进行动作复测，
  `/tmp/md_wla-native-20261020-r14` 仍是未包含该修正的旧候选。此缺陷尚未被证明是本次不动的根因。
- 右手 slave 127 同时发生无效功能码、重试耗尽、BrokenPipe 和重新连接超时。
  这是电机测量串口链路故障，不只是触觉降级；不能仅凭日志穿插顺序认定它直接导致身体站立超时。
  Thor 最终报告 `active plan expired before replacement; session cannot resume`，手部动作未发送。
- 退出后只读核对：身体控制器和手部代理进程已退出，5557/5561 未监听；
  `CheckMode code=0 form=0 name=<empty>`，没有自动恢复原 `ai` 模式，不代表物理停止/站稳已验证。
  后续排查不自动重启控制器、不恢复运动模式、不发布动作，先保持现场可靠支撑。

### 同日动作前检查

2026-10-20：已重新连接 Thor 与机器人，完成本地回归、机器人完整编译和无设备 build-info 检查。
**默认入口仍为 r13，未提升或切换 r14，未启动身体控制器或手部代理，未发布动作或注入按键。**

- 本地 `MD_WLA_JSON_INCLUDE=/home/sia_luo/miniconda3/include python3 -m pytest tests -q -rs -p no:cacheprovider`：
  238 passed、1 skipped。
  跳过项要求 `REVO2_CORRELATION_SOURCE` 指向完整手部基线源码；本轮未提供该副本。
  `tests/native` 单独运行 7 passed。首次运行未给启动状态机测试提供头文件路径；随后复用现有 Conda
  nlohmann 头文件重跑全部测试通过，覆盖真实 guard 集成分支，无需安装新依赖。
- 源码来自基础 commit `18ce1790d839b788d5e6101604a0d24e1a742b2b` 上的未提交工作区，不能仅凭该 commit
  重建 r14。精确生成文件与头文件保存在工作站 `/tmp/md_wla-native-20261020-r14/`；同目录包含
  `manifest.json`、`build-inputs.json`、`robot-build-receipt.json` 与 `deployment-result.json`。
- 使用 `prepare_md_wla_native.py --output /tmp/md_wla-native-20261020-r14` 生成一次候选，随后通过
  `build_md_wla_native_remote.py --candidate /tmp/md_wla-native-20261020-r14` 在机器人编译。
  机器人候选位于 `/tmp/md_wla-native-20261020-r14/sonic-controller/target/release/g1_deploy_onnx_ref`；
  构建回执为机器人 `/tmp/md_wla-native-20261020-r14/build-receipt.json`。动态依赖均可解析，
  DDS 库仍引用临时构建树，尚不能当作持久部署资产；候选和构建树为后续部署暂留，不能提前删除。
- 候选 `--md_wla-build-info` 确认 `startup_sequence_revision=14`、
  `startup_row_gap_wait_supported=true`、`startup_rpc_phase_once=true`，并报告
  `controller_constructed=false`、`hardware_io=false`。
- 两端 `sync_deployment.py --check` 均为 `changed: []`。相机检查取得带身份元数据的真实帧；
  Thor 的 job65887-step2200 Revo2 模型服务 `status` 通过。这不代表真实观测推理或物理控制验收通过。
- 只读 `CheckMode` 返回 `code=0 form=0 name=ai`，未释放当前模式。检查后相机服务仍 active，
  手部代理服务仍 inactive，5557/5561 未监听。进入动作测试前仍需现场确认支撑、急停和控制权交接。

### 上次中断记录

2026-10-19：现场仍为 **r13 + 手部修复提交 `895d45a7…`**。
r14 的实现与离线回归用例已写入本仓库；本轮执行命令返回
`[deadline_exceeded] Workspace Disconnected`，因此**尚无新增测试通过、原生构建通过或部署完成的证据**。
此前 r13 的测试数字不作为 r14 的验证结果。

操作者已离开办公室，本轮不再连接机器人、启动控制进程、发布动作或注入按键。
恢复工作区连接后先完成本地验证；机器人构建和现场动作验收分别进行。

## 问题与修复范围

19:20 左右的 r13 日志显示 `motor_startup=0 normal_command_written=0 verified_stand=0`，
故障是 `md_wla_startup_permission_or_release_failed`，没有进入站立或模型交权路径。
旧代码在远程调用（RPC）前后调用同一个布尔许可函数，将“当前动作行暂时不可用”和
LowState、操作员许可等条件混在一起；一次返回 false 就可能置为不可恢复故障。

这确认了代码的错误处理缺陷，但现有现场日志没有逐阶段时序，仍不能唯一确认当次究竟是动作行空档
还是其他许可条件失效。r14 同时修复等待语义与日志，避免继续凭关闭行猜测。

## 实现

- 新增 `native/md_wla/startup_sequence.hpp`，由 `prepare_md_wla_native.py` 接入控制器。
- 阶段依次为 `await_request → query → release → settle → confirm → authorize → started`；
  初次查询没有活动模式时直接进入 `authorize`，跳过 release/settle/confirm。
- 每次启动线程回调最多执行一次 SDK RPC：初查一次、释放至多一次、释放后确认至多一次。
  缓存阶段结果，不因动作行空档重跑已完成的 RPC。
- RPC 前缺少当前行：保持在原阶段等待，不调用 RPC。
  RPC 后只有动作行不可用：保留成功的 RPC 结果，下一阶段等新行。
- 5 秒释放后稳定等待用单调时钟分阶段轮询，无长时间 sleep，也不反复查询/释放。
  等待期间仍轮询原来的 guard；真正失联、计划/时钟过期、STOP 均不会因“等待”而被延长。
- 最终授权必须再次取得新 ticket，在 `wla_control_mutex_` 和 `Guard::PublishIfApplicable` 的原子边界
  内重新检查停止、操作员许可和 LowState。ticket 在 Acquire 与提交之间失效时只等待新 ticket，
  不给旧 ticket 换时间、不重复 RPC、不重置 guard、不重启故障会话。
- RPC 错误、异常、停止、启动请求撤销、LowState 失效、时钟倒退均终止序列。
  已有 guard 的具体 fault 优先保留。
- RPC 在控制互斥锁之外运行，原 SDK 的 5 秒调用超时保持不变。
  原传输 500 ms、动作行/计划/时钟期限、r13 站立确认和平滑交权逻辑均未放宽。

## 诊断输出

- 等待行增加 `startup_phase=`、`startup_wait=`（如 `no_current_row`、`release_settle`、
  `current_row_commit_pending`）。
- 每个返回的 RPC 输出名称、阶段、返回码及模式名，不再被后续许可检查覆盖。
- 故障输出 `failed_from=`、`last_rpc=`、`rpc_returned=`、`rpc_code=` 和具体 fault。
  `rpc_returned=false` 表示 RPC 没有正常返回，不能把初始 code=0 误读为成功。
- 构建信息新增 `startup_sequence_revision: 14`、`startup_row_gap_wait_supported: true`、
  `startup_rpc_phase_once: true`；`standing_transition_revision` 仍为 13，表示继承该修复。

## 回归用例

`tests/native/startup_sequence_check.cpp` 运行真正的 C++ helper，使用假 RPC 与可控时钟，不访问硬件。
包含初查前后空档、释放/确认阶段等待、不重复 RPC、最终原子授权失效后等待，
每个阶段的停止/撤销/LowState/guard fault，RPC 返回错误或抛异常，以及故障来源记录。
提供 nlohmann 头文件时还验证真实 guard：短暂行空档不 fault，而 500 ms 真正失联仍不可恢复。

`tests/native/test_startup_sequence.py` 编译运行该用例，并检查生成的控制器使用新状态机、
RPC 不持有控制锁、最终授权仍受原子 guard 约束、构建信息及诊断字段存在。

恢复工作区后的本地命令：

```bash
cd /home/sia_luo/Project/md_wla_brainco
MD_WLA_JSON_INCLUDE=/tmp/md-wla-headers python3 -m pytest tests/native -q
python3 -m pytest tests -q
python3 src/md_wla_deploy_kit/prepare_md_wla_native.py \
  --output /tmp/md_wla-native-20261019-r14
```

若 `/tmp/md-wla-headers` 已被清除，测试仍可编译不依赖 JSON 的状态机检查；真实 guard 分支需要
恢复该头文件依赖，不能把它未参与的结果描述成“真实 guard 已验证”。
完整机器人构建与无设备构建信息检查已于 2026-10-20 通过；持久资产提升和启动器切换尚未执行。

## 恢复现场后的顺序

1. 本地回归与生成检查通过后，机器人可达时仅做构建/无设备检查，不启动接管。
2. 在无人持有控制器时提升候选并显式切换版本；手部独立修复提交不变。
3. 有可靠支撑、急停可用时，先验证 `]`：观察启动阶段是否只等待而不误 fault、各 RPC 是否只调用一次，
   再核对实测关节目标保持。暂不按 `[`。
4. 上一步通过后，再单独验收 `[` 平滑交权、动作时双手反馈和停止效果。
