# 设计 spec:大拇指改为「任务空间」求解(task-space thumb)

> 本文是**待实现改动的设计稿(spec)**,不是实现本身。它规定如何重写手套→Revo2
> 的**大拇指**映射(仅 viz / calibrated teleop preview 路径),经用户确认后据此
> 出实施计划并编码。

- 日期:2026-07-02
- 分支:`feature/glove-viz`(拇指标定/可视化那条线所在分支)
- 触发:用户戴真手套实测——Manus 参考实现拇指好用、我们的"对掌弯曲都不对"。
- 参考实现:`/tmp/manus_doc/manus-teleoperation-revo2/`(BrainCo 官方 Manus→Revo2,
  同一只 Revo2 手,同一份 `brainco_right.urdf`)。
- 关联代码:`src/revo2_control/{virdyn.py,thumb_swing_twist.py,palm_basis.py,
  revo2_urdf.py,hand_calibration.py,glove_fk.py}`、`examples/glove_viz.py`。
- 关联记忆:[[revo2-dof-mapping]] [[studio-bone-fk-is-the-fix]]
  [[teleop-viz-review-findings]] [[no-terminal-testing]]

---

## 1. 问题诊断

现状:大拇指走**关节空间**解。把拇指 CMC 的四元数用 swing-twist 拆成
"对掌角(twist about 掌面法向)"和"弯曲角(swing)",各自靠手调常数
(`virdyn._OPP_REST_AZ = -0.836`、`_OPP_GAIN = 1.20`)+ 选对法向轴。

代码自身承认的三处坑,正好对应"对掌弯曲都不对":
- `virdyn.py` `_thumb_opposition` docstring:"**LIVE WEAR-TEST STILL NEEDED**",
  `_OPP_REST_AZ/_OPP_GAIN` 仅在合成运动上验证过、**从未戴真手套确认**。
- `palm_basis.py`:选错 swing-twist 轴是"the bug that doomed the earlier
  URDF-axis attempt"。
- `revo2_urdf.py:737`:对掌与弯曲"**cross-talk under wrist roll(field-observed
  bug)**"。

**根因判断:** 这不是调一个常数能救的,是策略在跟数据较劲。关节空间解需要
正确拆分 CMC 旋转 + 正确选轴 + 两个易错常数,任何一处偏都同时污染对掌和弯曲。

**Manus 为什么好用:** 它走**任务空间**。`dex_retargeting` 向量优化器只把机器人
**拇指尖**开到人手拇指尖指的方向(wrist→tip 向量,scale 0.8),从不拆 CMC 关节。
终点匹配鲁棒、两个自由度天然解耦。(注:Manus 自己代码里 `retarget_node.py`
仍吐槽"大拇指旋转映射差"、并加了手势相似度 hack——说明拇指是公认难点,但它的
任务空间 baseline 已明显强过我们的关节空间解。)

## 2. 方案(已确认:方案 A —— 解析任务空间;弯曲用混合信号)

> **2026-07-02 原型实测修订。** 下方结论由把核心函数原型跑在真实
> `studio_bone_fk` 几何上得出(不是纸面推导)。实测数据见 §2.0。

### 2.0 原型实测(设计的经验依据)

在 identity rest 几何上注入合成拇指运动,实测:

| 检查 | 结果 | 结论 |
|---|---|---|
| 对掌/弯曲解耦 | 绕掌面法向转→只动对掌(dFlex=0.000);绕横掌轴→只动弯曲 | ✅ 主干成立 |
| heading 不变性 | 整手 yaw 0.3/0.7/1.5→两信号变化 0.0000 | ✅ 完美 |
| 对掌量级 | 单节点扫过程 opp_az 从 −0.91 单调到满,标定后 0→38→73→100% | ✅ 对掌干净、满量程 |
| **弯曲量级** | 拇指扣到攥死(每关节 0.7rad),task-space flex-elevation 只动 **~0.25rad** | ❌ 信噪比差,需 4–7× gain→抖 |
| **对掌 rest 基线** | 静止时 opp_az ≈ **−0.91**(非 0),左手 ≈ −0.91 但 gain 符号相反 | ❌ 回退常数不能拍脑袋填 0 |

**据此的两处设计修订:**
- **弯曲改用高信噪比的骨节相对角**(实测 0.8rad 输入→0.8rad 输出,~1:1),
  **不用** task-space 仰角。→ **混合方案**。
- **回退常数从 identity 几何反推、分左右手**(见 §3)。

### 2.1 机器人自由度与信号选择

机器人拇指只有 2 个可控自由度(`thumb_metacarpal_joint` 绕 Z=对掌,
`thumb_proximal_joint` 绕 X=弯曲,`thumb_distal_joint` = mimic proximal ×1;
URDF 限位 metacarpal `0–1.5184`、proximal/distal `0–1.0472`)。

**对掌(修好你的主诉)= 任务空间指尖方位角**;**弯曲 = 骨节相对角**(各取所长):

1. **对掌 opp_azimuth**:`studio_bone_fk_tips`(**已存在**)拿拇指尖世界位置,
   取 **v = wrist(node 0) → 拇指尖**(与 Manus 一致),用 `palm_basis` 的
   `up`/`lateral`(**已存在** `palm_basis_from_frame`)投影:
   `opp_azimuth = atan2(v·lateral, v·up)`。用完整拇指尖(现在只用 metacarpal
   单根骨,丢了远端信息)。这是把 Manus 解耦优势解析化——对掌天然满量程、
   heading 不变(§2.0 实测)。
2. **弯曲**:沿用现有 `revo2_urdf._rel_bone_angle`——
   `proximal_raw = rel(ThumbFinger, ThumbFinger1)`(CMC/MCP 弯曲),
   `distal_raw = rel(ThumbFinger1, ThumbFinger2)`(IP)。实测 ~1:1 高信噪比。
   注:机器人 distal mimic proximal,所以真正驱动的是 proximal;distal_raw 仅
   用于标定/telemetry 与将来解耦,当前 `distal=proximal`。

> **为什么不两个自由度都用指尖(纯任务空间)?** §2.0 实测:短拇指扣向掌心时
> 指尖仰角只压缩到 ~0.25rad,要放大 4–7× 才够量程,把噪声一起放大→弯曲抖。
> 骨节相对角对弯曲是 ~2rad 干净大信号。任务空间擅长"横扫过掌"的大角度对掌,
> 不擅长"扣拇指"的弯曲。

**同时彻底删掉 swing-twist:** 旧代码对掌=twist、弯曲=swing+骨节角,**都**被同一
根错轴污染,所以"两个都不对"。混合方案对掌换指尖方位角、弯曲用**纯骨节角**
(去掉被污染的 swing 项),两个坏源头一起拔掉。

### 2.2 新模块 `src/revo2_control/thumb_task_space.py`

### 2.1 新模块 `src/revo2_control/thumb_task_space.py`

一个**纯几何、无状态、可离线单测**的函数(**只算对掌**;弯曲留在
`revo2_urdf` 用骨节角):

```
thumb_opposition_azimuth(frame, side="right", palm_basis=None) -> float   # opp_azimuth_rad
```

- 仅依赖 `glove_fk`(`studio_bone_fk` + `studio_bone_fk_tips`)与掌心坐标系
  (自带 `_palm_axes_world`,与 `palm_basis_from_frame` 同一套 Gram-Schmidt + 左手翻转);
  无 SDK、无串口。
- `palm_basis`:标定时传入用户 `palm_basis` dict(`up`/`lateral`/`palm_normal`,
  wrist-local),函数内用 `world_rot[0]` 旋回世界系后投影,使 capture 与 apply
  用同一套轴、在手腕滚转下也不串;为 None 时用 live 几何(§2.0 实测:None 路径
  heading 不变性完美)。
- 接受 raw ctypes `GloveMocapData`(`.quaternion`)或 `GloveFrame`(`.quaternions`),
  复用 `virdyn._all_node_quats` 的双源约定。
- NaN 安全:`|v|<1e-9` 返回 `0.0`。
- 同模块附带 `ThumbSmoother`(§4)。

## 3. 标定复用(键位/UI 全不动,只改"录什么")

现有键 C/V/B/G 已接线(`examples/glove_viz.py:929-939`),**不动 UI、不动键位**,
只改每个键*记录的量*,并把 `hand_calibration.CURRENT_SIGNAL_VERSION` 升到 **4**
(老标定按现有 loader 机制自动失效、提示重标,防止用旧语义数字跑新算法)。

键语义(**对掌走新的任务空间信号;弯曲复用现有骨节角标定机制**):

| 键 | 姿势 | 现在录 | 改成录 |
|---|---|---|---|
| **C** | 静止(拇指自然收) | 对掌方位角 + CMC-flex swing + palm_basis | **rest 对掌方位角(任务空间)** + 拇指骨节 zero(复用 `finger_zero_rad`)+ palm_basis |
| **V** | 拇指对掌到极限 | full 方位角 → 拟合 opp gain | **full 对掌方位角(任务空间)→ `gain_opp`** |
| **B** | 拇指纯扣向掌心 | CMC swing + MCP → thumb prox full | **拇指 full 骨节角 → `finger_full_rad[thumb_*]`**(复用四指同款逐关节 gain) |
| **G** | 四指握拳 | 四指 full | 不变 |

apply(在 `revo2_urdf.revo2_joint_angles_from_glove` 的拇指段):

```
# 对掌:任务空间方位角,两点线性(与现有 apply_thumb_opposition 同构)
opp = thumb_opposition_azimuth(frame, side, palm_basis)
metacarpal = clamp((opp - rest_opp_az) * gain_opp, 0, limit(metacarpal))  # ~1.5184

# 弯曲:骨节相对角,复用现有 apply_finger_curl(逐关节 zero+gain+净化门)
prox_raw = _rel_bone_angle(quats, ThumbFinger, ThumbFinger1)
proximal = apply_finger_curl(thumb_proximal_joint, prox_raw, ...)          # ~1.0472
distal   = proximal    # URDF mimic ×1
```

- `HandCalibration` 字段:**对掌**新增/沿用 `rest_opp_az_rad` + `gain_opp`
  (语义同现有 `rest_az_rad`/`gain`,可直接复用这两个字段名减少改动)。
  **弯曲**完全复用现有 `finger_zero_rad`/`finger_full_rad` + `apply_finger_curl`
  ——拇指两个关节名 `<side>_thumb_proximal_joint`/`_distal_joint` 已在其键空间里,
  只是 zero/full 现在录**纯骨节角**(去掉旧的 CMC-swing 项)。
- **未标定回退(§2.0 实测反推,分左右手,不能填 0):**

  | 常数 | right | left |
  |---|---|---|
  | `_TS_OPP_REST` (rest 方位角) | **−0.910** | **−0.910** |
  | `_TS_OPP_GAIN` (=1.5184/swing) | **+4.23** | **−4.47** |

  弯曲回退沿用现有 `_CURL_DEADZONE=0.15` + `_CURL_GAIN_PROXIMAL/DISTAL`(四指同款,
  已验证)。→ 不标定时对掌也能动到大致满量程、方向正确(旧计划填 0 会让对掌恒为 0)。
- capture 助手:`capture_full_opposition` 读 `thumb_opposition_azimuth`;
  `capture_thumb_bend` 读 `_rel_bone_angle`(与 apply 对齐);`capture_rest` 两者都录。

## 4. 低通滤波(抄 Manus 压抖)

Manus 有 `low_pass_alpha=0.5`。拇指尖是 FK 末端最易抖(尤其对掌信号)。加一个
**极小一阶 EMA**,作用于拇指标量:`s ← α·new + (1-α)·s`,`α` 默认 0.5、GUI 可调。

- 放在 `thumb_task_space.ThumbSmoother` 小类(**有状态**),由 GUI/teleop 循环持有
  一个实例。**纯求解函数保持无状态、可单测**;滤波是调用方可选包一层。
- 四指不动(用户确认四指够用)。

## 5. 测试与验证

**离线单测(终端可自动跑;阈值按 §2.0 实测量级,不得为凑绿而放宽):**
- 绕掌面法向扫(纯对掌):对掌方位角单调变化,单节点 1.2rad 输入下位移 **>0.25rad**
  (实测 0.30);弯曲骨节角 ≈不变(**解耦**)。
- 扣向掌心(纯弯曲,累积注入 CMC+MCP+IP):弯曲骨节角 ~1:1 跟随(0.8→~0.8);
  对掌方位角 ≈不变。
- 各自单调 + 标定后能打满各自 URDF 量程(实测标定 gain_opp≈4.2 时 0→100%)。
- 整手绕手腕轴 yaw:对掌方位角(palm_basis=None 路径)变化 **==0**(实测 0.0000,
  **heading 不变性**)。
- 回退常数:未标定时右手对掌从 rest 扫到 full 覆盖 ~0..100%(用 §3 表中 −0.910/+4.23)。

**真机验证(关键,按用户硬规则 [[no-terminal-testing]] 在 GUI 里做,不在终端喊动作):**
用户戴真手套 → 按 C/V/B 标定 → GUI 里看 URDF 拇指:对掌时只对掌、扣指时只扣、
能碰到其它指尖、朝向对。确认后**替换掉那条一直没消的 "LIVE WEAR-TEST STILL
NEEDED" caveat**,再谈 `feature/glove-viz` 合并。

## 6. 范围边界(YAGNI)

- **不碰**四指映射、**不碰**真手驱动路径(`revo2_joint_angles_from_positions`,
  positions→angles 供 6 电机,那条另有来源)、**不引入** `dex_retargeting`。
- 只重写 viz / calibrated teleop preview 那条拇指路径(`revo2_joint_angles_from_glove`
  的拇指段)+ 新增 `thumb_task_space.py` + 复用标定键 + 拇指标量滤波。
- `virdyn._thumb_opposition` / `thumb_swing_twist.thumb_cmc_swing_twist` **删除**
  (混合方案不再用 swing-twist);若 `glove_viz` 的 `thumb_swing_twist_telemetry`
  仍引用则一并清理。实施时先 grep 确认无其它调用方。

## 7. 交付清单

1. `src/revo2_control/thumb_task_space.py`(新):`thumb_opposition_azimuth`(仅对掌)
   + `_palm_axes_world`(内部)+ `ThumbSmoother`。
2. `src/revo2_control/hand_calibration.py`:对掌复用 `rest_az_rad`/`gain`(读任务空间
   方位角);弯曲复用 `finger_zero_rad`/`finger_full_rad`/`apply_finger_curl`(读纯骨节角);
   capture 助手改读源对齐;`CURRENT_SIGNAL_VERSION = 4`。
3. `src/revo2_control/revo2_urdf.py`:`revo2_joint_angles_from_glove` 拇指段——对掌用
   `thumb_opposition_azimuth`、弯曲用 `_rel_bone_angle`;删 swing-twist 分支;
   **分左右手**回退常数 `_TS_OPP_REST/_TS_OPP_GAIN`(§3 表)。
4. `examples/glove_viz.py`:`ThumbSmoother` 实例持有 + `α` 可调(键位/标定 UI 不变);
   HUD 显示对掌方位角标量。
5. 单测:`tests/test_thumb_task_space.py`(阈值按 §2.0 实测)。
6. 文档:改 `_thumb_opposition` 遗留 caveat(或随删除清理);README/OVERVIEW 同步。
7. 删除:`thumb_swing_twist.py` + 其测试(若 grep 无调用方)。
