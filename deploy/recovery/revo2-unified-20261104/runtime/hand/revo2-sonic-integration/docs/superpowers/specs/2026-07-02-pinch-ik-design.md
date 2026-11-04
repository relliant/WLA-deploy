# 设计 spec:捏合对相对向量 IK(pinch IK)

> 本文是**待实现改动的设计稿(spec)**,不是实现本身。规定如何让 GUI 预览里
> 机械手的**拇指↔食指、拇指↔中指指尖能真正贴合**(捏合),经用户确认后据此
> 出实施计划并编码。

- 日期:2026-07-02
- 分支:`feature/glove-viz`
- 触发:戴手套实测——拇指跟食/中指指尖"碰不到、差一截"。逐关节角度映射下
  拇指/各指各自独立解算,指尖落点不重合(几何比例差 + 无接触耦合)。
- 参考:Manus `dex_retargeting` DexPilot **向量投影**(相对向量匹配,不追绝对位置)。
- 关联:[[thumb-task-space-hybrid]] [[revo2-dof-mapping]] [[no-terminal-testing]]

---

## 1. 问题与根因

现状 `revo2_joint_angles_from_glove`:拇指(对掌+弯曲)、每根长指(弯曲)**各自独立**
把手套关节角映射到机器人,**指尖之间无任何"靠拢/接触"耦合**。人手↔机器人手
几何比例不同(指长、拇指根位、掌宽),**关节角对 ≠ 指尖位置重合**,所以你捏合了、
机器人两指尖仍差一截。人手捏合靠视觉/触觉闭环实时微调,逐关节映射切断了这个闭环。

## 2. 关键运动学约束(已核实,决定方案形态)

`brainco_right.urdf` 实测每指**独立**可动自由度:
- **拇指:2**(`thumb_metacarpal` 绕Z=对掌 + `thumb_proximal` 绕X=弯曲;`thumb_distal`=mimic proximal×1)
- **食指/中指:各 1**(`*_proximal` 弯曲;`*_distal`=mimic×1.155)

**推论:纯"任意 3D 指尖位置 IK"在 Revo2 上做不到**——食/中指尖被锁在一条 1维曲线上,
给任意目标点无解。故 **不做绝对位置 IK**(用户已确认排除)。

**可行且正确的收窄:捏合对相对向量 IK(DexPilot 式)。** 不追绝对指尖位置,而是让
机器人**(拇尖−食尖)向量**匹配手套的同一对向量。捏合时该向量趋近 0,机器人两指
也被拉到趋近 0。用两指合起来的 3 个自由度满足一个 3维相对向量目标——**可解**,
且绕开单指自由度不足。这正是 Manus"感觉好"的机理。

## 3. 方案:捏合对相对向量 IK(纯预览层)

### 3.1 优化目标(每帧)

待解 4 个关节角 `q = [thumb_metacarpal, thumb_proximal, index_proximal, middle_proximal]`
(拇指 distal / 食中指 distal 由 URDF mimic 自动跟动,不入解向量)。

手套指尖(已有 `glove_fk.studio_bone_fk_tips`):`T*`=拇尖, `I*`=食尖, `M*`=中尖。
目标相对向量(乘缩放 `scale` 补人手↔机器人尺寸差):
```
v_TI* = scale · (I* − T*)
v_TM* = scale · (M* − T*)
```
机器人指尖由 `revo2_urdf.revo2_fk(q)` 前向算出 → `T(q), I(q), M(q)`,
`v_TI(q)=I(q)−T(q)`, `v_TM(q)=M(q)−T(q)`。目标:
```
minimize  ‖v_TI(q) − v_TI*‖²  +  ‖v_TM(q) − v_TM*‖²  +  λ·‖q − q_curl‖²
```
- `q_curl` = 现有 `revo2_joint_angles_from_glove` 常规解算出的那 4 个角(**正则目标 + 初值**)。
- 正则项 `λ·‖q−q_curl‖²`:欠约束(食/中指仅 1 自由度,相对向量约束不满)时把解
  拉回常规解,保证稳定、不乱跳、张手时退化回现有行为。`λ` 一次性常数(实现时定,
  典型 1e-2 量级,以"捏合能贴合但张手不漂"为准)。

### 3.2 求解器

小型 **Gauss-Newton / LM 迭代**,纯 numpy,雅可比**数值差分**(4维、每帧 15 步、
<1ms)。**warm-start(已延后 — final-review Issue 3):** 原设计想用上一帧解做初值;
实现后发现每帧从 `q_curl` 重新初始化已足够平滑,遂删除未接线的 `prev_q`/`q_init`
死代码。若 Task 7 实测抖动再补真正 warm-start。
每步后把 `q` **clamp 到 URDF limit**(拇指对掌 0–1.5184、弯曲 0–1.0472、
食/中 0–1.41,经 `limit(joint_name)` 取,不硬编码)。**无新依赖**(不引入
pinocchio/nlopt/dex_retargeting)。

### 3.3 软混合触发(不硬开关)

IK 不全程接管;只在"捏合意图"出现时逐渐介入,避免张手时乱吸附:
- 手套指尖距离 `d_TI = |I*−T*|`(中指 `d_TM` 同理)。
- 权重 `w = smoothstep(d_far, d_near, d)`:`d≥d_far`→`w=0`(纯走现有解算,零干扰);
  `d≤d_near`→`w=1`(纯 IK);中间平滑过渡。
- **拇↔食、拇↔中各自独立算 w**(谁近谁接管)。IK 解出 4 个角后,按各指相关的 w
  与常规解 `q_curl` 混合:`q_final = (1−w)·q_curl + w·q_ik`(拇指取两对 w 的 max)。
- 效果:张手时行为与现在**完全一致**,只有做捏合动作时 IK 才渐进接管,天然平滑。

### 3.4 缩放标定 `scale`(治"差一截")

`scale` ≈ 机器人手尺寸 / 用户手尺寸,让"用户捏合(手套两指尖到其接触距离)"精确映射
到"机器人两指尖距离≈0"。
- **新标定键 `P`(Pinch)**:用户把拇指与食指尖**真的捏在一起**、按 `P` → 记录当下
  手套 `d_TI` 作为"接触基准";`scale` 由它与机器人几何自动算出,持久化(复用 v4
  校准文件机制,新增 `pinch_scale` / `pinch_ref_d` 字段,随 signal_version 走)。
- 未标定回退:一个几何推导的默认 `scale`(量级同 Manus 的 0.8),能用但可能差一点;
  标定后精确贴合。`d_near/d_far` 由接触基准 + 一次性比例推出(实现时定)。

### 3.5 新模块 `src/revo2_control/pinch_ik.py`

纯几何、无 SDK/串口、可离线单测。核心:
```
solve_pinch_ik(glove_frame, q_curl, side="right", scale=..., n_iter=5) -> Dict[str,float]
```
- 输入常规解 `q_curl`(4角)+ 手套帧;输出优化后的 4 个关节角(已 clamp)。
- warm-start(已延后 — final-review Issue 3):当前每帧从 `q_curl` 初始化,不持有
  上一帧解;`prev_q` 参数与 `q_init` 死代码已删除。若 Task 7 实测抖动再补。
- 混合权重 `w` 的计算(`pinch_weights(glove_frame,...)`)也在本模块,供调用方混合。

## 4. 集成

- 接入点:`revo2_urdf.revo2_joint_angles_from_glove` —— 先算常规解(现有逻辑,含
  上次的 hybrid 拇指),得到 `q_curl`;再调 `pinch_ik` 得 `q_ik` 与权重 `w`;
  按 3.3 混合,**覆盖 `thumb_metacarpal/thumb_proximal/index_proximal/middle_proximal`
  这 4 个角**(及其 mimic 的 distal)。其余关节(无名/小指、四指常规)不动。
- GUI(`examples/glove_viz.py`,teleop 路径):`P` 键标定捏合基准;HUD 显示
  `d_TI/d_TM`、当前 `w`、IK 残差,便于现场看"正在接管/贴合了没"。
- 真手驱动路径 `revo2_joint_angles_from_positions` **完全不动**。

## 5. 测试与验证

**离线单测(终端自动跑;阈值以实测几何为准,不得为凑绿放宽):**
- **捏合贴合**:合成手套 quats 使 `studio_bone_fk_tips` 下拇尖与食尖重合 → 断言
  IK 后机器人拇尖↔食尖距离**显著小于**常规解的距离(证明"差一截"被补上)。
- **收敛**:GN 对典型捏合目标 3–5 步内残差单调降到阈值下。
- **退化/稳定**:`w=0`(张手)时输出 == 常规解(零干扰);欠约束时正则拉住,不发散/不 NaN。
- **warm-start 连续性**:相邻帧目标微变 → 解连续、无跳变。
- **限位**:解始终在 URDF limit 内,绝不越界。

**真机验证(关键,按 [[no-terminal-testing]] 在 GUI 做,不在终端喊动作):**
`--teleop` 启动 → C/V/B 常规标定 + `P` 捏合标定 → 拇指捏食指/中指 → 看机械手两指尖
**真正并拢贴合**、张手时手型正常不乱吸附。确认后再谈合并。

## 6. 范围边界(YAGNI)

- 只做**拇↔食、拇↔中**两组捏合对的**预览层** IK。
- **不碰**四指常规解算、无名/小指、真手驱动路径;**不引入** dex_retargeting/pinocchio/nlopt;
  **不做** 3D 绝对位置 IK(自由度不足,已确认)。

## 7. 交付清单

1. `src/revo2_control/pinch_ik.py`(新):`solve_pinch_ik` + `pinch_weights` + GN 迭代 + 数值雅可比。
2. `src/revo2_control/hand_calibration.py`:新增 `pinch_scale`/`pinch_ref_d` 字段 + `P` 捕获助手 + 持久化;必要时 signal_version 处理。
3. `src/revo2_control/revo2_urdf.py`:`revo2_joint_angles_from_glove` 接入 pinch IK + 软混合覆盖那 4 个角。
4. `examples/glove_viz.py`:`N` 键标定 + HUD 显示 `d_TI/d_TM`、`w`、残差。(warm-start 已延后,见 §3.2/§3.5,调用方无需持有上一帧解。)
5. 单测:`tests/test_pinch_ik.py`(贴合/收敛/退化/连续/限位)。
6. 真机验收(用户戴手套,GUI)。
