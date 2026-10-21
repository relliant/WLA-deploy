# r13：站立保持与手部执行确认修复（已部署，物理交权待验收）

2026-10-19 已将 r13 提升到机器人持久资产并切换默认入口；手部运行时已切换到独立、干净的修复提交
`895d45a7f8945dc398b280cdee9ce4040f3bd8ff`（父提交 `bbde633377f4c2e1771595d34867392e449b7470`）。
代码与无硬件验证通过；重启前联合检查被右手 slave 127 的设备信息读取超时阻断，重启后重新验证通过。
当前启动实例上双手与身体联合零按键运行通过；**实机站立保持、交权跳变和动作中确认竞争仍待现场验收**。
本轮没有注入 `]` / `[`、没有运行 Thor 动作发布端，也没有改动 systemd 服务。

## 1. 身体：持续保持、实测关节门、平滑交权

代码：`native/md_wla/standing_transition.hpp`，由
`src/md_wla_deploy_kit/prepare_md_wla_native.py` 生成到原生控制器中。

r11 的 WAIT 阶段保留 INIT 末尾的电机命令和旧动作行 ticket；ticket 过期或计划被替换后，
写入守卫会拒绝继续发送。旧的“default standing pose reached”来自计时器/状态转换，
没有实测关节收敛证明。WLA 交权也没有使用其他模式已有的目标过渡逻辑。

r13 的变化：

- INIT 与 WAIT 都通过本地站立目标生成路径更新命令，并取得当时有效的 ticket。
  **只更新本地站立目标的授权，不给旧模型输出换 ticket**；写 DDS 前仍重新检查同一 ticket。
- 从实测初始关节位置做 3 秒平滑插值；只有观察到新的成功 DDS 写入才推进 ramp，
  调度中断不通过补算大步长“追赶”进度。
- 关节位置最大误差 ≤0.12 rad、速度绝对值最大值 ≤0.30 rad/s，且成功写入新鲜度 <150 ms，
  连续满足 500 ms，才允许进入交权等待。15 秒仍未完成首次收敛则 fault，不能绕过。
- 新提示为 `measured joints converged`、`joint targets verified and held`。
  这些只确认关节目标与写入条件；**不是姿态平衡、足底接触或物理站稳的证明**。
- `[` 后采用 2 秒 smoothstep 权重过渡；关节位置目标额外按每关节 0.5 rad/s 限速。
  限速在过渡后仍保留，防止最后一步补跳；单次计算时间步最多按 50 ms 计。
  该限制可能改变模型的平衡响应，需要有支撑的现场验证，不能直接据此做无支撑行走。
- 过渡路径的目标速度设为 0，避免把不对应于受限位置轨迹的速度前馈直接叠上去。
- 只有完成位置过渡且该标记的命令确实写入 DDS，才允许身体心跳报告 `enabled`、进一步使能双手。
- 手部/身体停止保护、动作行/计划期限与显式按键保持生效；本轮未增加任何时间上限。

候选识别：`--md_wla-build-info` 返回 `standing_transition_revision: 13`、
`standing_requires_measured_convergence: true`、`model_handover_blended: true`。
只能对已知支持此提前返回分支的候选使用此参数。

## 2. 手部：保持在途请求记录不可变

代码：`src/md_wla_deploy_kit/revo2_agent_correlation_patch.py`。

部署中的 `_dispatch_moves` 以 `(session_id, seq)` 保存待确认记录，但去重键还包含截止时间。
身体心跳更新时，同一命令的有效截止时间会变化，可能再次派发并覆盖原记录；
原请求确认到达时，截止时间不同，触发 `right_applied_correlation_mismatch`。
此竞争已使用部署源码及内存 worker 复现。

修复：同一侧、同一 session/seq 只要尚有在途记录，就不再次派发、覆盖它。
确认、明确丢弃、取消或恢复按原有流程退休记录；新 seq 仍可继续提交。
**所有 ACK 字段比对仍保留，原截止时间不延长，未知/伪造/重复确认仍按原规则处理。**
本轮复现证明这是一个真实缺陷，但尚没有故障瞬间的 actual/expected 元组，
因此不声称已经证明每次现场 correlation fault 都只由这一竞争引起。
USB/串口超时、CRC 错误也不会因此被修好。

生成手部候选（工作站离线操作，不在机器人现役 checkout 内修改）：

```bash
python3 src/md_wla_deploy_kit/revo2_agent_correlation_patch.py \
  --source-root /path/to/clean-local-revo2-checkout \
  --output-root /tmp/revo2-correlation-fixed --release
```

工具要求基线 commit 与完整源文件 blob 都匹配，拒绝脏 checkout、已有输出、嵌套目录。
默认输出未提交候选；`--release` 使用固定提交身份、时间和内容，生成可重现的干净子提交，
把 commit/tree ID 作为外部回执返回（不把自身提交号写回提交内容）。
本次发布子提交为 `895d45a7f8945dc398b280cdee9ce4040f3bd8ff`，仅改代理源文件及补丁回执两个文件。
现役启动器仍检查 HEAD 与 clean 工作区，没有关闭身份检查或使用运行期 monkeypatch。

## 3. 验证与当前状态

- 全部本地回归：**224 passed**（含实际部署手部源文件 blob/AST 校验，C++ 测试包含真实 lease guard）。
- C++ 测试覆盖：没有成功写入不能完成 ramp、仅计时不代表到位、位置/速度/写入新鲜度门、
  过渡单步限速、调度间隔限制、非有限状态拒绝、旧 ticket 拒绝与 sticky fault。
- 手部回归覆盖：原截止时间覆盖竞争、修复后接受原请求确认、generation 更新、新 seq、
  伪造/缺失/重复确认、丢弃、取消、左右恢复边界。
- r13 在机器人 GCC9 / CUDA11.4 / TensorRT8.5 环境完整构建通过，编译约 97 秒；
  decoder 未重建、planner 未下载。无设备 `build-info` 与进程不存在检查通过。
- 本地与机器人构建候选原位于 `/tmp/md_wla-native-20261019-r13`，构建二进制大小 5,868,000 字节。
  构建工具以后也将临时源码/日志放到机器人 `/tmp`，不新建 `experiments`；本次机器人重启已清除临时构建树，
  持久资产仍可独立加载。
- 本轮发布回归 **236 passed**（包含实际部署基线手部源文件校验与 C++ guard）；上一轮修复回归为 224 项。
- 机器人手部运行时原有的 parent/state/worker 三组无硬件测试 **138 passed**，使用手部 Python 3.10 环境。
- r13 已提升到 `assets/native-controller-20261019-r13/g1_deploy_onnx_ref`，原 r11 资产仍保留。
  提升时只用 `patchelf --set-rpath` 把临时 DDS 库目录替换为持久共享源码下的同字节库；`.text` 完全不变，
  `ldd` 没有 `/tmp` 或缺失依赖。最终 SHA-256 为
  `960dc4078e9e58736c18a77c55a58dfee3da7333ea846cfe1e420b15e1926ae1`；
  构建原始二进制 SHA-256 为 `26c5834572b4df2e2ec9360fe460282041a22149df2c5b20903efc51d57c0821`。
- 手部修复已装入唯一的 `runtime/hand/revo2-sonic-integration` checkout，HEAD 为 `895d45a7…`、工作区干净。
  同步工具核验机器人与 Thor 的 `tools/` 均为 `changed: []`；Thor 本轮没有需更新的文件。
- 运行态回执与回滚身份在机器人 `service/release-r13.json`，二进制提升回执在新资产的 `promotion.json`。
- 重启前联合未使能验证（零按键、无发布端）：左手初始化完成；右手 slave 127 多次读取寄存器 901 超时后退出，
  身体控制器因此没有启动，不是成功结果。未进入 ACK 路径，也没有据此判定新的 USB 供电根因。
  同一启动实例上的单独 r13 检查通过（1085 条身体测量、零电机写入）。这两次 `/tmp` 原始日志随后随重启清空。
- 在新 boot `d5b38f20-e2e7-466a-afb7-d37d24f433d4` 上重新联合验证通过：
  25 秒窗口内收到 1170 条双手反馈、1088 条身体测量与 1088 条 `disarmed` 心跳。
  双手电机反馈全程 `disarm`、`hands.*.fault` 为空、`last_applied_seq=-1`；身体退出码 0，
  `motor_startup=0 normal_command_written=0 verified_stand=0 blended_model_written=0`。
- 最后一次手部关闭使用生产同样的 owner-stdin EOF 通道，代理退出码 1 对应预期的
  `launcher_owner_channel_lost` 清理，worker 全部退出，无串口属主与端口残留。
  初次新 boot 诊断直接向 agent 主进程发 SIGTERM 留下了工作进程，已按唯一进程组和日志路径确认属主后清理；
  该次不作为清理验收结果，最终以上述 EOF 重测为准。
- 右手触觉仍有独立降级：`IncompleteTouchSensorMask`（期望 `0x1f`，实际 `0x0f`）及
  `tactile_acquisition_disabled_after_transport_recovery`。代理报告 `motor_control_continues=true`，
  电机位置反馈检查可通过，但不能称触觉或串口稳定性已完全修好。这些事件已写入持久验证摘要。
- 当前验证摘要持久保存在 `service/release-r13-validation-latest.json`，并并入 `service/release-r13.json`。
  当前原始日志在 `/tmp/md-wla-r13-validation-d5700d64d8`。验证结束后 5557/5561/5562 关闭、串口无属主；
  相机与模型服务未改动。此结果验证加载、反馈和零命令退出，不验证实际站立或平滑交权。

## 4. 后续现场验收顺序

1. 当前双手已可就绪，不需要重复构建或改默认地址；右手仍有触觉降级，需先确认电机反馈持续有效，
   单独排查触觉掩码/恢复问题，不能把本轮通过的电机反馈检查当作触觉恢复证明。
2. 机器人有可靠支撑、硬件急停可用时，只测试 `]`：查看真实关节误差、速度、持续写入情况，
   确认目标保持有效；若只是阻尼/不收敛，保留失败，不按 `[` 绕过。
3. 单独测试 `[` 的位置过渡与双手使能时刻；确认无跳变、无关联错误，再延长运行时间。
4. 实测停止、失联、手部断流行为。离线测试、编译成功、关节收敛都不能代替这些物理验收。
