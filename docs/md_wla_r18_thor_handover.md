# r18：已验证本地站立后的 Thor 身体 token 接入

> 当前正式启动、停止与双手使能规则见 [正式控制器说明](md_wla_controller.md)。以下保留旧版本链路及历史记录。

## 状态与冻结基线（2026-10-21）

- 操作者确认 r17d 能正常站立。成功运行是机器人
  `experiments/native-fixed-c5227928c096413b9942f14d911b5a47`，本地策略推理持续增长，
  末次周期日志 2831 个策略 tick、29812 次 SDK 接受写入，最大写入间隔 2 ms；
  最后因预设 60 秒验证期限停止，操作者随后退出进程。
- 本地站立物理通过来自操作者报告，不是从计数推断。Thor 动作、双手及物理停止未验收。
- r17d 二进制和原启动入口保持不变。工作站冻结目录 `releases/native-standing-r17d/`
  保留二进制、16 个精确构建输入的压缩覆盖包、SHA-256 清单、回执及成功运行证据。
  机器人 r17d 资产内也保留 `source-overlay.tar.gz`、`build-inputs.json`、`standing-acceptance.json`。
  不使用未提交工作区的基础 commit 冒充完整版本，也未创建 Git commit。

## r18 实现及验证边界

独立候选 `assets/native-controller-20261021-r18/g1_deploy_onnx_ref`，SHA-256：
`ea1b02b9c4ed87add57f14b540f00041583acbae287b9b39da68016a07b9e051`。
本地站立循环源文件 `local_policy_methods.hpp` 不变，通过生成器叠加以下切换逻辑：

- `]` 仍运行 r17d 的本地 encoder+decoder，远端收包本身不交权。
- `ThorPolicyInput` 使用原严格 v4/`md_wla.lease.v1` 解析器和 guard 订阅 `5556/wla_pose`，
  记录 received/accepted/rejected、当前行状态和拒绝原因。
- `[` 是一次性请求，只在本地策略已运行且初始 3 秒混合完成、实测传感器有效、
  最近 SDK 接受的本地目标新鲜、当前模型 ticket 可提交时交权。
  物理站稳仍由操作者确认；按键过早、缺行或原子提交失败时被消费，不因后续来包自动执行。
- 交权后跳过 encoder，将当次 Thor token64 输入同一 decoder；实测状态历史和动作映射沿用本地路径。
  从最近 SDK 接受的本地关节目标做 3 秒 smoothstep 混合，不直接跳到第一条目标。
- 模型目标携带推理时的同一张不可变 ticket，缓冲与 DDS 写入仍检查它；绝不重新取 ticket
  给过期模型目标续权。缺当前行不运行旧 token；原模型时钟/行/计划/传输期限没有改动。
- 交权后故障走已有 sticky 停止，观测保留；不自动回退/重使能。明确 sender STOP 仍停止本地运动。
- **本次仅身体**：body 心跳一直不授予手部 enabled，`wla_model_ready=false`，不传手部动作许可。
  手部代理只是提供模型需要的真实双手反馈；该入口会打开串口，不能称为完全无手部设备访问。
- 原 60 秒总验证窗口未改，从本地电机授权开始计算，包含站立等待和交权，不是 60 秒 Thor 动作时间。

验证完成：**257 passed、1 skipped**，包含真实 guard 的单次交权/STOP/sticky fault，以及
编译运行生成的 local/Thor tick 函数，核对 local encoder 选择、Thor token 旁路、缺行不推理、
推理后 ticket 失效不提交。原生构建、依赖解析、build-info、两引擎检查及完整参数 dry-run 通过。
相机被动帧检查通过；无 controller/hand agent 被本轮启动，没有实际发布动作或注入按键。

Thor job65887-step2200 服务状态通过；第一次录制输入测试因响应计划过期失败，
一次有界复测通过，未延长截止时间，两次均 `robot_commands_sent=0`。
回执分别为 Thor `experiments/operations/20261021T022905.034321Z-recorded-smoke.json` 和
`20261021T023048.704207Z-recorded-smoke.json`。录制输入通过不代表实时链路或物理交权通过。

## 尚需现场验收

旧链路曾有行时间窗空档、右手测量故障。本次接入没有掩盖这些问题：若 receiver 没有持续接受当前行，
或手部反馈失效，应停止而不是反复按 `[`。r18 交权尚未实机验收，不能称已完成端到端任务。
不要使用带双手许可的 `md_wla_thor_live.sh` 代替下面的 body-only 命令。

### 机器人终端

先确认旧控制器已退出、可靠支撑和硬件急停可用：

```bash
cd /home/unitree/lsy/md_wla_deploy
.venv-native/bin/python -B tools/md_wla_thor_follow.py --permit-controller-start
```

入口先检查相机，再启动手部代理以提供真实反馈，双手 ready 后才进入前台控制器。
若手部串口出错或未 ready，不进入交权。按 `]` 启动本地站立，确认实体站稳及 `blend_active=0`。

### Thor 终端

```bash
cd /home/nvidia/lsy/md_wla_depoly/g1_brainco
.venv-md_wla-bridge/bin/python -B tools/run_entry.py md_wla_thor_start.py \
  --bundle releases/md_wla-revo2-job65887-step2200/bundle \
  --instruction 'Pick up the white block and place it on the blue plate.' \
  --duration-s 30 --accept-host-observed-diagnostic --permit-body-actuation
```

该指令只用于先前相同布置下的身体流检查，不代表没有双手动作也能完成抓放任务。
等 `BODY_STREAM_PUBLISHING`，再核对机器人 `[Thor receiver] source=local accepted=...` 持续增长，
没有 model_fault，且存在 `row_current=1`；只有操作者确认现场适合交权时按一次 `[`，不要回车。
应出现 `[Thor handover] accepted explicit [`，随后 `source=thor` 和 `thor_inferences` 增长。
拒绝时根据原因排查，不保留旧按键，不自动重试。

异常时机器人终端 `o/O` 软件停止，危险时硬件急停，最后 `Ctrl+C` 退出。
Thor 停止、动作流失效或总验证窗口结束可能使机器人停止，现场必须持续保持安全支撑。

### 回退

先退出 r18，再使用未改动的站立基线：

```bash
cd /home/unitree/lsy/md_wla_deploy
.venv-native/bin/python -B tools/md_wla_local_stand.py --permit-controller-start
```

## 清理范围

- 机器人：删除 11 个未引用的旧 native-controller 资产，共 64,649,924 字节；
  保留 r17d、r18，以及被旧通用入口引用的 r13。共享 decoder、encoder、相机、手部运行时与环境保留。
- 工作站：删除 19 个废弃 `/tmp/md_wla-native-*` 生成目录，共 27,116,145 字节；
  r17d 冻结完成后另删除其本地和机器人临时构建树，不影响持久运行依赖。
- Thor：已核对，无此类临时 native 候选；模型服务和输入资产未删除。NAS 未操作。
- 历史运行证据未批量删除；r18 临时构建树暂留供本次交权验收。清理回执在
  机器人 `service/cleanup-native-20261021.json` 和工作站冻结目录的 `cleanup-local.json`。
