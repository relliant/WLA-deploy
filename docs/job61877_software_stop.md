# Job61877 身体软件停止快捷入口

项目根目录的 `estop.sh` 请求停止当前部署的 SONIC 身体控制器。**它不是整机硬件急停，当前不覆盖 BrainCo 双手。** 使用前先运行 `--check` 只读检查；本地测试、远端检查和真实停止验收是不同层次。最新执行记录见文末 `experiments` 链接；网络可达或检查程序可运行均不能代替真机停止验收。

## 使用

在本工作站的项目根目录执行：

```bash
# 仅本地预览，不连接机器人、不发送信号。
bash estop.sh --dry-run

# 通过 SSH 只读验证当前身体进程；不向控制器发送信号（包括 signal 0）。
bash estop.sh --check
# 使用有线地址进行同一只读检查：
bash estop.sh --check --wired

# 立即请求身体停止，无二次确认。请由有权停止本次控制的现场操作者使用。
bash estop.sh

# 若当前工作站具备机器人有线管理网络路由，可显式选用有线地址。
bash estop.sh --wired
```

默认 SSH 目标是 `unitree@192.168.103.74`；`--wired` 为 `unitree@192.168.123.164`。使用当前用户的 `~/.ssh/config`、`~/.ssh/id_ed25519` 和已登记的 `~/.ssh/known_hosts`，保持严格主机密钥校验，不交互输入密码、不自动切换主机或重试。

紧急情况优先执行已确认的现场硬件急停流程，保持人员远离机器人运动范围。软件停止可能切换阻尼，**阻尼不保证机器人继续站立**。SSH/Wi-Fi 不提供实时停止保证；不要等待脚本结束才执行硬件急停。

## 只读检查边界

`--check` 可用于下一步机器人只读验证，不部署文件、不打开设备、不启动/停止现场服务。它检查唯一可见匹配进程、UID、运行中二进制哈希、SIGTERM 处理器、启动时间、可执行文件 inode，并实际打开/轮询/关闭 pidfd。哈希计算后再次检查进程集合和身份。`--check` 与 `--dry-run` 互斥，同时使用退出 `2`。

通过时返回 `0`，输出 `status: read_only_check_passed`、`no_signal_sent: true`、`pidfd_open_verified: true`；同时明确 `signal_delivery_verified: false`、`control_ownership_verified: false`。检查分支在发送函数前返回，既不发送 SIGTERM，也不使用 signal 0 探测权限。外层超时仍可终止本次 SSH 客户端/检查辅助进程，绝不向既有控制器发送超时信号。

只读结果不能证明内核支持/允许 `pidfd_send_signal`，尤其 Python 3.8 的 syscall 424 路径没有在机器人上试发；它也不证明机器人控制权独占、阻尼已执行、物理停止或双手停止。不可读的其他 `/proc/*/exe` 不在可见范围内，其他路径控制程序也不在匹配范围内。进程身份检查是快照，不能锁住后续 exec、处理器改变或监督程序重启。

## 实际范围

脚本仅匹配机器人上 `unitree` 所有的以下可执行文件，要求唯一匹配：

`/home/unitree/lsy/md_wla_deploy/sonic-controller/target/release/g1_deploy_onnx_ref`

对运行中 `/proc/<pid>/exe` 所指向的文件计算 SHA-256，要求为：

`9142430b8cb0fc5d5a6394d7c49af2fc0d6a6cc29a54de7265f89097121f1bf2`

还会检查进程启动时间和 SIGTERM 处理器是否已安装、是否被忽略/阻塞；使用进程文件描述符（pidfd）避免进程号复用后误发信号。缺少 pidfd 支持或权限时直接报错，不退回存在复用风险的数字 PID kill。

校验通过后只发送一次 `SIGTERM`，最多观察退出 3 秒。SSH 连接超时 3 秒，远端检查程序时限 10 秒，本地 SSH 总时限 15 秒，超时回收另有最多 1 秒宽限。超时终止的仅是连接/检查程序，**不会升级强杀身体控制器**。

原生控制器收信号后的预期流程是设置停止标记，正常线程中调用 `Stop()`，尝试写入阻尼并退出。构建记录中的主循环支持该路径；旧完整源码显示阻尼写入前存在无显式超时的线程等待。因此信号送达、进程退出都不能证明执行器已停止，也不能保证阻尼已经到达机器人。

当前脚本不会停止或修改：

- 独立 BrainCo/Revo2 手部控制进程、串口或旧遥操作。
- Thor 模型服务、相机、动作发布程序或其他项目进程。
- 可能负责重新启动控制器的 supervisor/systemd 单元。

退出后会再做一次同路径进程检查，有新进程则报错；这只是一个快照，不能阻止之后重启。正式动作前仍须完成单一控制归属、禁止自动重新使能及身体/双手停止行为的现场验收。

BrainCo 手部当前缺少与实际运行版本绑定、已验收的独立停止入口。历史源码的退出清理不能证明当前机器上的双手一定停止，所以这里不使用猜测的 SIGTERM、宽泛 `pkill`、串口抢占、零 token 或停止模型服务来冒充急停。

## 结果与退出码

远端结果逐行输出 JSON，始终包含 `physical_stop_verified: false` 和 `brainco_hands_stopped: false`。

- `0`：帮助、本地预览，或 `--check` 只读检查通过；不表示任何设备停止。
- `2`：参数冲突/未知参数或缺少本地依赖。
- `3`：仅停止模式：观察到目标身体进程退出，复查未见同路径进程；整体停止仍未验证。
- `4`：目标不存在、不唯一、检查中目标集合改变或在请求前退出，没有可靠完成本次检查/停止请求。
- `5`：发送了 SIGTERM，但未在 3 秒内确认退出；没有自动强杀。
- `6`：退出后又发现同路径进程；没有追踪并停止新进程。
- `7`：身份/哈希/信号处理器/pidfd 校验失败，或其他请求/确认错误。
- `124`：通常为本地/远端 GNU timeout 到期；`255`：通常为 SSH 连接/认证/主机密钥校验失败。
- 其他非零值：依赖、SSH 或超时错误。停止模式连接中断时信号可能已发送，不能据此断言“没有动作”。

`--check` 只读模式若异常收到停止专用返回码 `3/5/6`，外层统一改为 `7`，不会输出身体退出提示。

本脚本的实际停止调用有意不返回 `0`，防止上层自动化将它当作整机安全确认。运行记录如需保存，请写入 `experiments` 下新的运行目录。

## 本地依据与测试

- [本次二进制构建身份](../experiments/job61877-resume-20261012-r1/sonic-build-final-receipt.json)。
- [本次构建收集的主循环片段](../experiments/job61877-resume-20261012-r1/sonic-build-sdk.txt)。
- [双机启动边界](job61877_thor_robot_startup.md)。

本地检查，不连接机器人。真实信号只发送给测试自己创建、位于独立临时目录的 dummy 子进程；关闭这些子进程使用其私有 stdin，不强杀：

```bash
bash -n estop.sh
python3 -I -B tests/test_estop.py
```

本地测试覆盖 Bash 语法及嵌入 Python 3.8 语法解析、pidfd 打开/SIGTERM/观察退出、libc syscall 434/424 回退、只读检查不调用任何信号函数且子进程保持存活、不退出处理器超时不升级、重复进程及错误哈希/缺少处理器拒绝，以及两个目标地址的 `--check` 参数传递与错误返回。测试内的 SSH 始终是 PATH 隔离的本地 mock；测试中的连接失败和超时退出码不能当作现场网络验证。

复核材料统一在 `experiments/job61877-preaction-stop-20261012-r2/estop/`，执行结果保留在该目录而非本文：

- [最新本地复核](../experiments/job61877-preaction-stop-20261012-r2/estop/20261012T104524.077498Z-local/result.json)：包含测试数量、结果及代码哈希；同目录 `tests.json` 保留自建子进程的 pidfd/信号证据。
- [最新机器人只读检查](../experiments/job61877-preaction-stop-20261012-r2/estop/20261012T104551.412878Z-remote-check/result.json)：同目录 `00-stdout.txt`、`00-stderr.txt` 保留目标匹配情况和原始返回值。
- `baseline-*`、`final-*` 与 `local-dummy-pidfd-evidence.json`：先前测试记录，保持原样，不能替代上述最新复核。
- `experiments/job61877-preaction-stop-20261012-r1/estop-offline/`：更早的脚本版本离线记录，其 `estop.sh` 哈希为 `25e14f4592e1b0fef0e6d57b253807951db379dada1d82c743226659d37654be`，不同于最新复核的 `aae614f8b0a4bcb3d7dd692167cacb0a61d93b0cd411c3022c68d22c1f7f03d0`。应按被测版本分别解释，不合并测试数量，也不直接套用旧报告的行号或缺口状态。


