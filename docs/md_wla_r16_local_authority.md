# r16：本地站姿授权与模型动作租约分离

## 当前交付（2026-10-20）

**现场验收失败，暂停继续使用下方历史启动流程。** 最新尝试已经证明网络独立的固定 PD ramp
不能作为 SONIC 本地站立策略闭环的替代，需恢复正确的 local policy hold 路径，不能再放宽收敛门槛。

### 14:55 现场结果与原版路径核对

- 机器人记录：`experiments/native-fixed-523fdeb25e3e4bf6ba04ca1fece47b12/`，PID 5154。
  默认模式 `ai` 释放/确认成功；ramp 在约 3 秒内完成。
  15 秒内 SDK 尝试/接受均 7500、拒绝 0、guard_skipped=0、max_dds_gap_ms=2；
  本轮没有 Thor 或手部代理，不能再以它们的网络/观测故障解释此轮失败。
- 初期左肩 yaw 实测从 1.57848 rad 变到约 0.437029 rad（2.04 秒），说明至少有实际关节变化；
  这不代表整机站稳。15 秒时右踝 pitch 实测 -0.614723 rad、目标 -0.363 rad，误差 0.251723 rad。
  首次收敛超时触发 `md_wla_stand_convergence_failed`，随后 `CreateDampingCommand()` 显式写
  `kp=0, kd=8, tau=0`。最终阻尼状态与该故障处理一致；不能将此前固定 PD 阶段称为站立策略成功。
- 当前 `scripts/md_wla_robot_start.py::native_argv()` 仅传 decoder、`--input-type zmq`、
  `--wla-fixed-endpoint`，没有 encoder/planner；生成器还明确拒绝 encoder/planner/Pico 混用，
  `Planner()` 在 WLA 下直接返回。`InitControl()` 不调用 `GatherObservations()` 或 `CreatePolicyCommand()`，
  只是固定 Kp/Kd 的 default_angles 插值/保持，达到全关节 0.12 rad 门槛后才能进入等待交权。
  策略 decoder 虽被加载，交权之前没有进入控制策略闭环。
- 对照基线 SONIC `src/g1/g1_deploy_onnx_ref/src/g1_deploy_onnx_ref.cpp`：
  `InitControl()` 的 3 秒 PD 只是过渡；`WAIT_FOR_CONTROL` 中 `pico_session_init_on_arm_` 分支
  调用 `ZMQManager::RefreshArmPolicyHold()`，启用本地 planner、确认 planner_motion 准备完成后进入 CONTROL。
  `RefreshArmPolicyHold()` 使用本地 IDLE/零移动指令；CONTROL 读取实测历史，
  `GatherTokenState()` 执行 encoder，`CreatePolicyCommand()` 执行 decoder，以闭环策略持续生成目标。
  `ZMQManager::handlePlannerInput()` 的 planner 输入超时也会设置 IDLE，而不是停止本地策略。
- AGX 当前可读源码 `/home/nvidia/lsy/teleoperation/g1_revo/source/sonic/gear_sonic_deploy/deploy.sh`
  明确组装 `model_encoder.onnx`、`model_decoder.onnx`、`--planner-file planner/target_vel/V2/planner_sonic.onnx`。
  本轮检查的机器人 `$ROOT/assets`/`sonic-controller` 只有 decoder ONNX/TRT；
  Thor `$ROOT/assets`/`releases` 无 ONNX，AGX 这份恢复源码的 `policy` 目录只有配置文件，
  没有就绪的同版本 encoder/planner 权重。历史 `/mnt/data` 来源访问异常，未继续遍历或修改挂载。
- 修复方向：保留安全初始化/停止，把本地 IDLE 策略闭环与 Thor token 的执行许可分开；
  先验证本地闭环站立，再显式切换外部 token。不能要求固定 PD 先完成策略本应完成的站立任务，
  也不能以零 token、随机参考动作或删除门槛替代经过核验的本地策略输入。
  本轮只读取与记录证据，没有再改控制代码、启动进程或发送动作。

### 历史构建与交付

当前候选为 **r16c**；r16b 的现场启动命令已撤回，不要继续使用旧候选。
代码与构建验证通过，但后续现场站立验收失败，见上；不宣称已解决阻尼不动的全部底层原因。
本轮没有启动身体控制器、手部代理或 Thor 动作发布端，没有注入按键，没有恢复运动模式。

- 完整本地回归：243 passed、1 skipped；真实 model guard 集成分支参与。
  跳过项仍是需要额外完整手部基线源码的校验。
- r16c 的机器人完整编译、依赖解析、build-info 与启动 dry-run 均通过。
  新回归在 guard 锁前后注入时间推进、LowState 失效与停止信号，验证不会写出过期命令；
  交权回归验证无当前行、原子提交失败和失去收敛时的按键不会在恢复后自动执行。
- 机器人持久候选：`/home/unitree/lsy/md_wla_deploy/assets/native-controller-20261020-r16c/g1_deploy_onnx_ref`。
  SHA-256：`fb898af8110fb8875baba5c4de970cd66b2808ed593b7fc0cd5a03bf00feab0d`。
  机器人掉电重启后原 `/tmp` 候选消失，已复用工作站精确源码重建；原始二进制 SHA-256 仍为
  `3d5977baf3ccf4aa4559c36d821aea9e31fde17ee21d8aa0f5b4a2fb26c741c5`，没有改控制逻辑。
  提升时仅用 patchelf 将 DDS 搜索路径改为持久共享目录，核对两份库逐字节一致、`.text` 未变，
  `ldd` 无 `/tmp` 或缺失依赖。持久路径的 build-info、入口 dry-run 均通过，未启动控制器。
  构建信息：`startup_sequence_revision=16`、`local_standing_independent_of_model=true`、
  `local_write_boundary_revision=1`、`handover_intent_one_shot=true`、
  `observations_survive_motion_fault=true`、`model_rearm_supported=false`；
  站立保护 revision 13、写入诊断 revision 15 继续保留。
- 工作站 `/tmp/md_wla-native-20261020-r16c/` 保存精确生成源码、helper 头文件、manifest、
  构建输入与回执；机器人同名目录保存构建树与 `build-receipt.json`。
  代码基于基础 commit `18ce1790d839b788d5e6101604a0d24e1a742b2b` 上的未提交工作区；
  仅基础 commit 不足以重建候选，精确生成源码才是本次构建输入。
- 持久资产目录内保留 `promotion.json`、候选 manifest 与恢复构建回执；工作站恢复日志为
  `/tmp/md_wla-native-20261020-r16c/recovery-build.log` 和 `recovery-build-receipt.json`。
  默认二进制仍指向 r13，现场显式选择 r16c；未改服务。

## 控制边界

`native/md_wla/local_authority.hpp` 以独立互斥锁管理
`Idle → Standing → Model` 和不可恢复的 `Fault`；锁顺序是 local authority → model guard。
本地许可不是模型 ticket，旧模型目标不能通过本地路径续权。

- **`]` 本地启动**：显式操作员许可、有效 LowState、查询/释放/确认运动模式后提交本地授权，
  不需要 Thor 动作行或时钟映射。新 StartupSequence 显式选择无模型行门槛，原有行门槛模式仍有回归。
- **本地 ramp/保持**：只使用新生成的默认站姿目标，携带本地生成时间而不是模型 ticket。
  每次 DDS 写入重新校验本地模式、信号、LowState 和小于 150 ms 的命令缓冲新鲜度；
  r16c 在等待 model guard 锁后、实际调用 SDK 前再次校验，边界失败退出所有锁后再置 sticky fault。
  只有 SDK 返回 true 才推进成功写入记录。站立误差、速度、稳定时长与 15 秒首次收敛期限未放宽。
- **`[` 交权**：仍要求实测站姿收敛、最近站姿写入和当前有效模型 ticket；
  在 authority/guard 的原子边界提交，失败的交权按键被消费，通信恢复不自动触发交权。
  收敛暂时丢失或站姿写入不新鲜时的按键也不会积压到恢复后；需重新按 `[`。
  交权后不自动退回本地站姿，也不重新标记模型目标为本地目标。
- **模型故障**：交权前，模型租约/计划/时钟故障只使模型流不可用，不中断本地站姿写入；
  交权后则撤销运动授权并走阻尼停止，不执行过期动作、不自动重使能。
  故障后的模型 guard 不重置，要再次执行模型控制仍需退出并建立新会话。
- **明确停止**：操作员 `o/O`、进程信号、LowState/缓冲失效、SDK 拒绝写入、首次站立不收敛等
  撤销运动许可。所有通过协议校验的发送端 STOP 也撤销本地许可，包括发送器退出时发送的 STOP；
  即使 model guard 先因超时 fault，STOP 仍独立锁存，原故障原因不被覆盖。
- **进程寿命**：运动故障后发送一次故障路径阻尼命令，继续身体观测与 fault 心跳；
  不因该故障返回主程序退出条件，session 子手部代理因此不会被连带关闭。
  `Ctrl+C` 才请求进程退出并执行原有清理。手部自身串口故障没有在本次被修复。

“观测服务继续运行”不代表“模型动作可以无限继续”；“本地保持”也不是平衡或硬件急停证明。
Thor 本身的计划过期退出逻辑及普通动作行的时间窗在本次没有放宽，也未新增自动重连/重使能。

## 历史首次现场验证（已失败，暂停复用）

以下仅保留当次命令以关联运行证据，不作为当前推荐启动流程：

```bash
cd /home/unitree/lsy/md_wla_deploy
.venv-native/bin/python -B -c '
import sys
from pathlib import Path
sys.path.insert(0, "tools")
import md_wla_robot_start as entry
entry.BINARY = Path("/home/unitree/lsy/md_wla_deploy/assets/native-controller-20261020-r16c/g1_deploy_onnx_ref")
raise SystemExit(entry.main(["--permit-controller-start"]))
'
```

先不启动 Thor、不启动手部代理。控制器初始化完毕后由操作者按一次 `]`，不要回车，不按 `[`。
观察 `[WLA stand progress]` 的 ramp、SDK 接受计数、写入间隔和关节实测误差。
首次收敛仍有 15 秒期限，不要通过改门槛绕过。异常时 `o/O` 请求软件停止，必要时硬件急停。
停止后本次进程应继续输出故障状态/观测，不能再次使能；完成采集后 `Ctrl+C` 退出。
实体停止、目标保持与平衡由现场确认，不能由软件退出码代替。

## 临时产物

r16/r16b 与 r16c 代码不同，不能混用。重启清除了机器人原临时构建树，不代表工作站副本被清理。
恢复后的 r16c 已提升到持久资产，运行及动态依赖不再引用 `/tmp`，重启不会再清除该交付。
本轮未主动删除工作站/机器人临时构建树，也未操作 NAS；后续清理与物理验收分开进行。
