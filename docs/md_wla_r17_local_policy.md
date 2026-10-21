# r17：本地 encoder + decoder 原地站立验证

## 当前交付：r17d（2026-10-21，操作者确认本地站立通过，已冻结）

操作者已确认机器人正常站立；对应运行 `native-fixed-c5227928c096413b9942f14d911b5a47`。
该结论仅覆盖本地站立，不覆盖 Thor 动作/双手或物理急停。r17d 二进制、入口和模型不再随新候选更换。
精确源码覆盖包、二进制与验收回执已冻结到工作站 `releases/native-standing-r17d/`，
机器人资产也保留相同源码覆盖包和验收标记；原本地/机器人 `/tmp` 构建树已清除。
Thor 身体接入使用独立 r18，见 [Thor 接入与回退](md_wla_r18_thor_handover.md)。

- 已部署 `assets/native-controller-20261021-r17d/g1_deploy_onnx_ref`，SHA-256
  `00512c6b8ceeb72a6633412634ddf781d0c8bda3bd0a12ad6ccfcc129303b8d1`。
  build-info 同时确认 `local_policy_argv_revision=1`、`local_sensor_snapshot_revision=1`、
  `thor_input_enabled=false`。站立控制逻辑、模型及 150 ms 阈值未改。
- `tools/md_wla_local_stand.py` 已切到 r17d，并拒绝缺少快照修复标记的旧二进制。
  同步后逐文件哈希检查 `changed: []`；其他机器人入口默认版本未改。
- 本地完整回归 **251 passed、1 skipped**；更新入口后的 3 项专项回归通过。
  机器人 GCC9/CUDA11.4/TensorRT8.5 完整构建通过，patchelf 仅替换 DDS 库搜索目录，
  `.text` 字节不变、共享库哈希一致，`ldd` 不含 `/tmp` 或缺失依赖。
- 生产 encoder/decoder loader 与 CUDA graph 检查通过：decoder 输入 994、encoder 输入 1762、
  token 64；复用既有引擎，没有换模型。完整生产 argv 的原生提前返回校验及入口 dry-run 通过。
  所有检查均没有构造 G1Deploy、启动手部代理、输入启动键或发送电机命令。
- 回执与日志保存在持久资产目录的 `promotion.json`、`build-receipt.json`、
  `candidate-manifest.json`、`engine-check.json/log` 和 `launcher-dry-run.json/log`。
  工作站 `releases/native-standing-r17d/` 保留精确生成源码覆盖包、helper、逐文件哈希及构建回执；
  这是现有未提交代码的构建输入，不能只凭基础 commit 重建。
- Thor SSH 本轮不可达，编译、部署直接连接机器人完成，不影响本地模式。
  此段记录的是动作前检查，后续操作者已完成站立验收。旧控制器资产和临时源码清理见 r18 记录；
  运行证据、模型与环境保留，NAS 未操作。

## 排查依据：新鲜样本被误判

操作者报告 r17c 在 `phase=init inference_ticks=0 history_samples=1` 后以
`md_wla_writer_lowstate_stale` 停止，没有进入本地策略闭环。这条旧错误不能证明实际 DDS 频率低：
`WlaLowStateFresh()` 被专用生成器转到完整传感器校验，任何失败都被写入器折叠成 stale。

已在离线回归中确定复现一个并发顺序缺陷：旧 `ValidateLocalPolicySensors()` 先取 `now`，再读
LowState/torso 快照；若回调恰在中间写入新样本，样本时间戳会晚于旧 `now`，于是被拒绝。
测试让回调仅推进 1 微秒，旧生产校验函数即失败；修复后同一用例通过，不需要改变频率或阈值。
旧现场日志没有具体分支/时间戳证据，不能据此断言此缺陷是当次故障的唯一原因。

- 修复：先取得两份不可变快照，之后读取比较时刻。仍拒绝真正的未来时间戳、缺失、150 ms
  及以上过期、非法四元数、非有限数值和超速；没有删除保护或放宽时限。
- 把失败原因拆为 `local_policy_lowstate/torso_missing`、`local_policy_lowstate/torso_timestamp_future`、
  `local_policy_lowstate/torso_stale`、四元数/陀螺/关节数值和速度错误；写入器直接保留具体原因，
  在实际写入前仍再次校验。成功路径不增加日志，不改变 PD/策略/模型和授权阶段。
- 新增编译执行生产校验函数的确定性测试，覆盖两条回调竞争、等待快照导致旧样本真正过期、
  149999999 ns/150000000 ns 边界和具体错误类型。完整回归 **251 passed、1 skipped**。
- 上次排查因机器人 SSH 超时停在本地验证；本次已部署 r17d，见上。
  没有改采样频率或网络设置；旧日志仍不能证明误判是现场故障的唯一原因。

## 历史 r17c 交付记录（2026-10-20）

最终候选 **r17c**。r17b 启动时被原版 argv 白名单拒绝（`Error: --input-type must be 'keyboard', ...`），
原因是 `local_standing` 未加入输入类型校验列表；该白名单已修正，并用完整生产 argv 做无设备校验。
r17b 的现场命令已撤回，不要再使用。没有进行物理站立验收。
本轮没有构造 G1Deploy、初始化机器人 DDS 控制通道、启动手部代理或发送电机命令。
没有恢复运动模式，也没有修改旧入口默认 r13。请只使用本页的本地专用入口，不复用 r16 命令。

- 全部本地回归：**250 passed、1 skipped**。跳过项为需要额外完整手部基线源码的校验。
- 原生完整构建、持久依赖解析、build-info、专用入口 dry-run 均通过；r17c 用完整生产 argv
  做了 `--local-policy-validate-argv` 无设备校验（退出码 0，`controller_constructed=0`）。
- 无机器人检查使用生产 PolicyEngine/EncoderEngine loader，完成 encoder TensorRT 缓存生成、
  两个模型加载和 CUDA graph capture；输出：`decoder_input=994 encoder_input=1762 token_dimensions=64`。
  这是模型引擎检查，不是真实反馈闭环或平衡证明。
- 持久二进制：`assets/native-controller-20261020-r17c/g1_deploy_onnx_ref`，SHA-256：
  `0c4392ac05f5824b9dc05f7a77cf5036bc8312bae1a0070915983cb416119c98`，
  构建信息含 `local_policy_argv_revision=1`。
- encoder：`assets/encoder-engine-sonic-v1-20261020/model_encoder.onnx`，SHA-256：
  `013ab0287236aa2721e13f1e936d699db982302d0de0bfcdae76d5c3245362d3`；
  encoder TRT：`f207e2fb0f949b3ca39ae0bfbda65092c63548cbcef3bdf92365ca078afac461`。
  复制自用户下载的 v1.0 文件，原下载不变。沿用现有 decoder/config，下载副本与部署副本哈希完全一致。
- 构建输入为基础 commit `18ce1790d839b788d5e6101604a0d24e1a742b2b` 上的未提交工作区；
  精确生成文件、helper 和回执保存在工作站 `/tmp/md_wla-native-20261020-r17c/`。
  生成命令：`python3 src/md_wla_deploy_kit/prepare_md_wla_native.py --local-policy-only --output <new-candidate>`。
  运行二进制及库不依赖 `/tmp`；r17c 临时构建树仍保留供核对，NAS 未操作。
  已检查依赖及进程后删除机器人上更早的中间版本 `/tmp/md_wla-native-20261020-r17` 和
  `assets/native-controller-20261020-r17`；r17b 的机器人资产保留，工作站对应目录尚未清理。

## 本次路径

1. **无动作启动**：专用入口校验 encoder、decoder、配置哈希，复用进程锁/资产校验/前台 TTY 门。
   仅键盘输入，没有动作订阅 socket；`[` 无法开启 Thor 输入。
2. **操作者 `]`**：沿用分阶段查询/释放/确认和本地授权；LowState 与 torso IMU 均要求小于 150 ms，
   拒绝无效四元数、非有限测量和超限关节速度。
3. **约 3 秒受控初始化**：仍从实测姿态 ramp 到默认目标，只有观测到 SDK 成功写入才推进。
   同时收集真实身体历史；不再要求 PD 阶段全关节误差小于 0.12 rad 才允许运行策略。
   ramp 完成只代表初始化进度，不声明站稳。
4. **本地策略**：至少 10 个新测量样本、连续覆盖至少 200 ms 后运行原 SONIC encoder 与 decoder。
   使用模式 0（g1）的静止命令参考：default_angles 经 hardware-to-policy 映射、零参考速度、
   单位直立参考四元数；参考朝向由原 UpdateHeadingState 与机器人实测 heading 对齐。
   只保留该模式四个 required observations，不回退 teleop/SMPL，不使用随机示例动作或零 token。
   根高度不在此模式的 required observations 中，不伪造实测高度。
5. **闭环持续更新**：decoder 使用实测 IMU/关节历史；last-action 历史由最近 SDK 接受的关节目标
   反归一化得到，而非把未写出的策略结果当作已执行动作。参考冻结不等于策略停止。
   使用原 PolicyHandover 的 3 秒平滑权重过渡；未采用 r13 为外部交权增加的持续 0.5 rad/s 限速。
6. **本次不交权**：输出一直报告 armed，不报告 enabled；没有手部代理或手部许可。
   Thor token 接入留待本地站立验收通过后实施，不存在可被意外触发的接入步骤。

控制 tick 使用推理前时间戳，过慢的推理不能给旧输入续期；buffer 和实际 DDS 写入边界都检查
150 ms 新鲜度。历史断档、输入/输出非法、SDK 写入失败和操作员停止均锁存故障，不能自动重使能。
模式引用是命令，不是测量，不是物理平衡证明。

## r17d 现场命令

确认电量、可靠支撑及硬件急停就绪。在机器人交互式前台终端执行，不启动 Thor 或手部代理：

```bash
cd /home/unitree/lsy/md_wla_deploy
.venv-native/bin/python -B tools/md_wla_local_stand.py --permit-controller-start
```

`Verified argv` 必须指向 `assets/native-controller-20261021-r17d/`；若仍显示 r17c，先停止排查入口。

模型与控制器初始化完成后按一次 `]`，不要回车。应出现：

```text
[Local policy] INIT -> encoder+decoder CONTROL; no Thor row; physical_standing_verified=0
[Local policy] phase=policy inference_ticks=... history_samples=... sdk_accepted=...
```

`inference_ticks` 持续增长证明本地推理在跑，不证明实体已站稳。操作者确认身体是否确实调整并保持，
保留日志中的运行目录。若仍阻尼不动或动作异常，按 `o/O` 请求软件停止；危险时用硬件急停。

**首次验证从电机授权起最多 60 秒（含 ramp/过渡），到期进入阻尼停止。** 不要等待它自动结束才采取
必要的现场停止措施。停止后保留观测进程，完成记录用 `Ctrl+C` 退出；故障进程不能重使能。
软件停止不能代替硬件急停。验证通过后再设计并测试 Thor 接入。

## 验证范围

编译执行的回归直接运行 local tick 函数，使用假的传感器/引擎和真实 ramp helper，检查：
PD 无法收敛时仍能在初始化完成后进入本地策略、每 tick 编码/解码、历史断档与传感器无效停止。
另验证映射排列、非法索引拒绝、入口禁用外部 session、保留前台许可与 hand-backend none。
操作者已确认本地原地站立通过；TensorRT 数值对照、Thor 交权、双手和其他场景的平衡能力未验收。
