# 2026-07-25 field runtime 合入记录

## 目的

把 `fix/field-runtime-convergence-20260723` 的现场运行改动合入 Revo2 权威
`main`，结束现场功能长期停留在独立分支的状态。SONIC 与 Revo2 仍是两个独立仓库，
不复制或合并源码。

## 保留的 main 功能

- 单向 commissioning hold 诊断仍保留，且不会被当作 commissioning approval。
- 可见左手验证记录及对应操作边界仍保留。
- 有界、无动作触觉探针及其测试仍保留。

## 合入的现场功能

- 单左手套流与手部输入遥测。
- 手部控制在瞬时传输、反馈和电流采样故障后的有界恢复。
- hand follow 只在操作者进入 `POSE` 后启用。
- 现场 tactile/feedback 数据与 SONIC agent state 合同。
- 移除未被真实执行层证明的软件 motion profile 要求。

## 本地验证

- 直接受合并影响的 6 个测试文件：161 passed。
- 完整 Revo2 测试集在现有 `sam3d` 环境中：1334 passed，26 skipped；
  其中唯一未通过项是离线 wheel 构建测试，因为该环境的 `build` 包没有
  `python -m build` 入口。
- 同一个离线 wheel 构建测试在现有 base 环境中单独重跑通过。没有安装或修改依赖。
- `git diff --check` 通过，自动合并未产生文本冲突。

## 边界

- 本次只进行本地 Git 合入和无硬件测试。
- 未推送远端，未部署到 Orin/G1，未打开串口，未发送运动命令。
- 以上测试不代表真机摇操、采集、恢复或触觉链路已经完成现场验收。
