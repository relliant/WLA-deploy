# Job 61877 训练配置核验与确认交接

编写日期：2026-10-13（UTC+8）。本文记录对实际训练任务 **Job 61877** 的配置核验与确认结果，供后续推理/部署/再训练交接使用。本文是核验结论与身份记录的交接，不是实机动作、重启训练或修改推理行为的授权。

## 0. 摘要（结论）

1. **Job 61877 就是 BrainCo 模型的实际训练任务**（不是 B1 step5000）。B1 step5000 仅是本次训练的**权重初始化来源**（`weight_only_initialization`，`fresh_global_step=0`），Job 61877 从该权重起训并独立产出自己的 checkpoint。
2. 训练配置、数据配置、模型配置、集群/运行时配置四类文件与 run manifest 的 `resolved_config`、bundle 的 `resolved_config`、checkpoint `checkpoint.json` **逐字段一致，已确认**。
3. 部署侧已固定的推理合同（State64 关节顺序 / 单位 / 采样链）在代码层面闭合，其中左右臂/手映射与 hand 自由度在上一轮核验中**修正过两处记录错误**，本文 §8 给出正确版本。
4. 唯一仍属实证的开放项：**训练 parquet `observation.state` 存的是绝对弧度还是减 `default_angles` 的增量**——代码合同（`radians` 单位 + 关节位置名 + 实机按绝对弧度喂入）强指向绝对弧度，但最终要以训练源 parquet 的一行数值范围抽样锁死（见 §11）。

## 1. 核验边界与证据来源

- 本次核验**未对集群做实时查询**（本工作站到 `ak.mondorobotics.com` 的出站代理返回 403，无法连到 Job 页面）。结论基于 2026-10-09 采集、已在 `experiments/` 内按 SHA-256 存证的快照，以及已认证训练源码。
- 训练源码以提交 `95cfdf86194a148684fb8971d4c12a112b26c655` 为准，`source_dirty=false`、`source_branch=(archive)`；源码文件级 SHA 已在 `source_verification.json` 逐文件核验。
- 本次核验的原始证据快照原先在 `experiments/job61877-d2-local-20261009-r1/`，该目录已于 2026-10-14 按清理决定整目录删除（见 `experiments/cleanup-20261014-r1/cleanup-record.md`）。本文记录的身份、字段与哈希是保留的结论；需要重新核验时按本文记录的身份从训练源重新取得，不复制权重与大份数据。当时逐项检查的文件清单见 §12。

## 2. Job 身份（已确认）

| 项 | 值 |
| --- | --- |
| Job ID | 61877 |
| Owner | `allen.he` |
| Task ID | 73099 |
| 训练源码 revision | `95cfdf86194a148684fb8971d4c12a112b26c655`（`source_dirty=false`） |
| Run root | `/data/nas_ray/home/allen.he/md_wla_brainco_sonic10_runs/brainco-exact10-32g-95cfdf86-20261008-r1` |
| 训练源码 workspace | `/data/nas_ray/md-ai-kit/allen.he/md_wla/brainco-source-95cfdf86194a148684fb8971d4c12a112b26c655/md_wla` |
| 创建时间 | 2026-10-08T07:44:53 UTC |
| 权重初始化来源 | B1 `brainco-b1-8g-781906b6-20261001-r1/checkpoints/step-5000`，`fresh_global_step=0`（权重初始化，非续训） |
| 选定 checkpoint | **step-55000，raw**（`selection_policy` 固定在首次观察时点，不追随新 step） |
| Bundle ID | `960350b67dd45ae16c441ba2523dd89c3adba1deafe2991eb681c1c8ae5ee032` |

- 观察时点存在两份 run manifest 快照：`job_observation.json`（观察于 2026-10-09 09:58:45 UTC，`latest_step=55000`）与 `inputs/copied/inputs/run_manifest.json`（后拷贝，`latest_step=60000`）。**选定的部署 step 固定在 55000**；60000 只是证明训练在其后继续推进，不影响已固定的选择。

## 3. 训练配置（已确认，逐字段）

来源：`configs/train/brainco_sonic10_action_only_stage_c_exact10.yaml`（认证源码内）。run manifest 与 bundle 的 `resolved_config` 与此一致。

| 字段 | 值 |
| --- | --- |
| `mode` | `brainco-action` |
| `schema_version` | `0.8` |
| `run_name` | `brainco-sonic10-stage-c-exact10-global64` |
| `data_profile` | `configs/data/brainco_psi_sonic10_v1.yaml` |
| `source_revision` | `e78fb93cc28912a3031a10b8656d32d7f0a2b867` |
| `split_hash` | `34a74026a02258b86a755934401994b81a7a181c76e1f6db677210dadd55154d` |
| `statistics_hash` | `54e437e8d875598a804c2588b9934732c8de6e9b0ca2786e078dc3de2ce10692` |
| `tasks` | `[12, 13, 14, 15]` |
| `motion_column` | `action.body_token` |
| `action_codec` | `brainco-psi-sonic10-action128-v1` |
| `action_architecture` | `n17-v2-pi05-16`（16 blocks） |
| `action_width` | 128 |
| `max_state_dim` | 64 |
| `state_history_frames` | 4 |
| `action_valid_steps` | 30 |
| `action_padded_steps` | 50 |
| `train_action` / `train_backbone` | `true` / `true` |
| `belief` | `{mode: baseline}` |
| `group_loss` | `mode=group`, `motion_weight=0.5`, `hand_weight=0.5` |
| `model_config` | `configs/model/qwen35_4b.yaml` |
| `video.max_long_edge` | 640 |
| `seed` | `20261001` |
| `sampling_strategy` | `exact-epoch` |
| `target_epochs` | 10 |
| `max_steps`（→ `effective_max_steps`） | 134710 |
| `batch_size` / `gradient_accumulation_steps` | 2 / 1 |
| `backbone_lr` / `action_lr` | `1.0e-7` / `1.0e-6` |
| `weight_decay` | `0.01` |
| `lr_warmup_steps` / `lr_schedule` / `lr_min_ratio` | 500 / `warmup_cosine` / `0.1` |
| `checkpoint_interval` / `evaluation_interval` | 5000 / 5000 |
| `evaluation_sampling_steps` | 4 |

补充（run manifest 记录，非 YAML 显式字段）：

- `effective_max_steps=134710`，`batches_per_epoch=13471`，`global_batch_size=64`（32 卡 × batch 2），`completed_epochs=4`（step 55000 时）。
- `sampling_strategy=exact-epoch`、`target_epochs=10` 是 Job 61877 新增字段，旧 B1 训练配置白名单没有；bundle 导出/加载不走训练 parser，因此不构成部署冲突（保留原字段，不删除以规避校验）。

## 4. 数据配置（已确认）

来源：`configs/data/brainco_psi_sonic10_v1.yaml`。

| 字段 | 值 |
| --- | --- |
| `dataset_id` | `brainco_psi_sonic10_v1` |
| `source_dataset` | `USC-PSI-Lab/psi-data` |
| `source_revision` | `e78fb93cc28912a3031a10b8656d32d7f0a2b867` |
| `source_splits` | train=`unifolm_sonic_lerobot_train`，original_val=`unifolm_sonic_lerobot_val` |
| `task_indices` | `[12, 13, 14, 15]` |
| `holdout_per_task` | 30 |
| `fps` | 30 |
| `camera` | `observation.images.egocentric` |
| `history_seconds` | `[-1.5, -1.0, -0.5, 0.0]`（oldest-first） |
| `action_columns` | motion=`action.body_token`，joints=`action` |
| `state_column` | `observation.state` |
| `state_width` | 64 |
| `motion_token_endpoints` | `[-1.0, 0.9375]`（fixed FSQ64） |

## 5. 集群 / 运行时配置（已确认）

来源：`configs/clusters/h100_brainco_psi.yaml` + run manifest 的 `runtime`。

| 项 | 值 |
| --- | --- |
| 训练卡 | 32（`world_size=32`，`fsdp_mesh_shape=[32]`，`saved_world_size=32`） |
| 并行后端 | FSDP2（`requested_backend=fsdp2`，`resolved_backend=fsdp2`，mesh dim `shard`） |
| 参数 / 输出 dtype | `bfloat16` / `bfloat16`；reduce `float32`；`cpu_offload=false` |
| torch | `2.8.0+cu128` |
| transformers | `5.3.0` |
| CUDA | `12.8` |
| Python | `3.11.14` |
| 数据挂载 | `source_roots.train` / `original_val` / `manifest_path` / `normalization_path` 见 cluster profile |
| `model_path` | `/data/nas_ray/home/yi.jiang/md_wla_models/Qwen3.5-4B-851bf6e` |
| `decoder_path` | `/data/nas_ray/home/yi.jiang/gear_sonic_official_release_v1/policy/release/model_decoder.onnx` |
| `initial_checkpoint` | `/data/nas_ray/home/yi.jiang/md_wla_runs/rx103-128g-production-from92k-20260925-r1/checkpoints/step-120000` |

模型分片与 wrap：backbone 32 层 `Qwen3_5DecoderLayer` + `action_expert` 16 块 `ActionExpertBlock` + `root:MDWLA`，`checkpoint_coverage.matched_modules` 全量命中（strict 覆盖范围）。

## 6. 模型配置（已确认）

来源：`configs/model/qwen35_4b.yaml`。

| 项 | 值 |
| --- | --- |
| `model_id` | `Qwen/Qwen3.5-4B` |
| `revision` | `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a` |
| `architecture` | `Qwen3_5ForConditionalGeneration` |
| `dtype` | `bfloat16` |
| `hidden_size` | 2560 |
| `text_layers` | 32（其中 full-attention 8 层） |
| `vision_depth` | 24，`vision_out_hidden_size=2560`，deepstack 空 |
| `max_image_long_edge` / `max_video_long_edge` | 960 / 960 |

checkpoint `checkpoint.json` 元数据一致：`backbone_model=Qwen/Qwen3.5-4B`、`backbone_revision=851bf6e…`、`data_fingerprint=d8c83b6a8dc72cae…`、`horizon=50`、`action_width=128`、`schema_version=0.8`。

## 7. 归一化与 codec 合同（已确认）

来源：checkpoint `assets/normalization.json`、`assets/codec.json`（bundle-inspection.json 同内容）。

- **state**：`canonical_indices=[0..28] ∪ [48..59]`，共 **41** 个激活槽，mean/std 各 41 项，`clip=5.0`，`count=941745`。
- **hand**：`canonical_indices=[65..70] ∪ [72..77]`，共 **12** 项（左右各 6），mean/std 各 12 项，`clip=5.0`。
- **motion**：`method=fixed_fsq64`，`low=-1.0`，`high=0.9375`（无 clip）。
- **codec**：`name=brainco-psi-sonic10-action128-v1`，`horizon=50`，`action_width=128`，`active_slots=[0..63] ∪ [65..70] ∪ [72..77]`（共 76 槽），`state_layout=canonical-state64-v1`。
- `statistics_hash=54e437e8…` 与 `normalization.json` 文件 SHA-256 是两个不同身份，两者都要保留。

## 8. 推理合同：关节顺序 / 单位 / 采样链（代码层面已闭合，含两处修正）

本段是上一轮核验的结论，用于把“训练 config 已确认”与“部署输入一致”串起来。

> **更正（2026-10-13）：手部关节名与单位已进一步修正。** 训练侧手关节为 `thumb_flex, thumb_opposition, index, middle, ring, pinky`，单位归一化 `0..1`，与 SDK 反馈/命令同名同序，标定为恒等映射（`feedback_matrix=I`、`feedback_bias=0`，不做弧度换算或顺序置换）。本节 §8.1/§8.3 中以 `thumb_1_joint / thumb_2_joint / middle_0_joint / middle_1_joint / index_0_joint / index_1_joint` 及 `radians` 描述手部的旧结论曾被现已删除的手部状态交接取代（见 [本地归档索引](archive_index.md)）；body/leg/arm/waist 关节的单位（弧度）与 State64 映射保持不变。

### 8.1 两处修正（上一轮记录错误，此处为正确版本）

1. **没有“空槽”，被丢掉的是 `thumb_0`**：source43 的 43 个名字全是真实关节名；`brainco_mapping()` 显式丢弃两个 `thumb_0`（`ignored_state=(slice(29,30), slice(36,37))` → source 29 `left_hand_thumb_0_joint`、source 36 `right_hand_thumb_0_joint`）。动作侧同理 `ignored_action=(slice(64,65), slice(71,72))`。**手部有效 6 DoF，不是 7**：`thumb_1, thumb_2, middle_0, middle_1, index_0, index_1`（左右各 6）。
2. **左右臂/手映射方向此前记反**，正确方向（`state_groups`，单位 `radians`）：

   | source | → canonical State64 |
   | --- | --- |
   | 右臂 22:29 | 0:7 right_arm |
   | 左臂 15:22 | 7:14 left_arm |
   | **右手 37:43** | **14:20 right_hand** |
   | **左手 30:36** | **20:26 left_hand** |
   | 腰 12:15 | 26:29 waist |
   | 右腿 6:12 | 48:54 right_leg |
   | 左腿 0:6 | 54:60 left_leg |

   canonical `right_hand=14:20`、`left_hand=20:26` 由 `contracts/state.py::CANONICAL_STATE_LAYOUT` 固定。

### 8.2 已闭合的关节序链路（实机 → 模型，纯 MuJoCo 序、无挪位）

1. `GatherRobotStateToLogger()`：硬件 q → `body_q[i] = unitree[mujoco_to_isaaclab[i]].q() - default_angles[...]`（IsaacLab 序、站姿减量，仅策略/动作内部约定）。
2. ZMQ `g1_debug` 发布时转回 MuJoCo 序并加回 default：`body_q_mujoco[i] = body_q[isaaclab_to_mujoco[i]] + default_angles[i]`（绝对弧度，0=LeftHipPitch … 28=RightWristYaw，与 `error_monitor.hpp::jointName` 一致）。
3. live `raw_state_from_feedback` 按名重排 `raw[:29]`；`STATE_NAMES[:29]` 与实机 `body_joint_names` 配置同为 MuJoCo 序，为恒等映射（README 明确“不得猜成训练顺序”）。
4. `state_codec.encode()` 43→64；41 个激活槽 = `range(0,29) ∪ range(48,60)`，其余（`29:48` 的 joint_reserved/双 eef/eef_reserved + `60:64` 的 head/mobile_base）必须精确为 0，`normalize_brainco_state` 强校验。

### 8.3 单位与采样

- 全部 body/leg/arm/waist/hand 组 `units="radians"`，`ColumnSpec units=("radians",)*43`；motion FSQ64 `unitless`，固定端点 `[-1.0, 0.9375]`。
- 历史 4 帧，`_HISTORY_OFFSETS=(-1.5,-1.0,-0.5,0.0)` oldest-first，30 Hz，锚点即最新帧。
- 有效模型输出为 30 步 body token64 + 左右各 6 维手动作，原生 30 Hz；不得重解释为 50 个有效动作，也不得整块 `[30,64]` 直发原生控制器。

## 9. GC 策略（已确认，符合训练 GC 规范）

run manifest `garbage_collection`：

| 字段 | 值 |
| --- | --- |
| `mode` | `periodic` |
| `interval` | 20 |
| `generation` | 2 |
| `boundary` | `completed_optimizer_step` |

即 Job 61877 走的是原生 GC 集成（`MD_WLA_GC_MODE=periodic`、`MD_WLA_GC_INTERVAL=20`），与训练 GC 规范一致。任何后续普通训练启动/续训应沿用该原生入口默认值，不使用 `automatic` 或 `gc_smoke_entry.py` 包装。

## 10. 核验方法与证据边界

- **字段一致性确认**：run manifest `resolved_config` = bundle `resolved_config` = 认证源码 YAML = checkpoint `assets/resolved_config.json`，四者逐字段一致；`fingerprints.data/source/split/statistics/effective_train` 五者与 `assets/fingerprints.json` 一致。
- **checkpoint 完整性**：step-55000 含 `_SUCCESS`、`checkpoint.json`（`global_step=55000`、`saved_world_size=32`）、`.metadata`、32 个 `__*_0.distcp` 分片、32 份 `rng-rank-*.json`、`assets/`。注意：`job_observation.json` 里 `referenced_shards_verified=false`，历史记录中分片引用未做逐字节核验；本地 `inputs/dcp/step-55000/` 已落地，如需更强保证应补分片 SHA 逐项核验。
- **严格跨设备数值一致性仍为失败**（见 `docs/md_wla_thor_robot_startup.md` §2）：本确认不改变这一状态，也不把它当成数值验收通过。
- 本文不覆盖：实机标定、双手双向标定、时钟映射、live_control 授权。这些仍按 `md_wla_thor_robot_startup.md` 的门槛推进。

## 11. 开放项

1. **（唯一实证开放项）训练 parquet `observation.state` 的单位口径**：确认其存的是绝对弧度还是 `- default_angles` 增量。代码合同（`radians` 单位 + 关节位置名 + 实机绝对弧度喂入）强指向绝对弧度；最终需抽训练源 parquet 一行看数值范围，锁死与归一化 mean/std 的口径对齐（对应部署 handoff §7.1 的“单位核验”）。
2. checkpoint 分片的逐字节引用核验（`referenced_shards_verified`）历史为 false，需时可补。
3. 观察时点之后训练仍在推进（manifest 已到 step 60000）；若需更早/更新的 step，必须重新查询并固定，不得自动追随新发布的 checkpoint。

## 12. 证据索引（原快照 `experiments/job61877-d2-local-20261009-r1/` 已于 2026-10-14 删除）

下面各条是当时逐项核验的文件；该本地快照已不存在，条目保留为“检查了哪些文件”的记录，其中的 `…/` 指原快照根目录，不是现存路径。

- 认证训练源码与四类配置：`experiments/job61877-d2-local-20261009-r1/authenticated-source/configs/{train,data,clusters,model}/…`
- run manifest（step 60000 快照）：`…/inputs/copied/inputs/run_manifest.json`
- job 观察（step 55000 快照，含 checkpoint 清单）：`…/inputs/job_observation.json`
- checkpoint 元数据：`…/inputs/dcp/step-55000/checkpoint.json`
- 源码逐文件核验：`…/inputs/source_verification.json`
- bundle 检查（resolved_config + normalization + codec）：`…/bundle-inspection.json`
- 推理合同：`…/inference_contract.json`
- checkpoint 选择：`…/inputs/selection.json`
- 证据文件 SHA-256 索引：`…/evidence-index.json`
