#!/usr/bin/env python3
"""Interactively capture seven natural poses from a pair of Virdyn gloves.

This tool records raw, callback-local left/right skeleton evidence only.  It
never imports a robot driver and never sends a Revo2 or G1 command.  Fitting is
performed later by ``fit_skeleton_task_calibration.py`` after the SDK process
has exited.

The output directory is mandatory and must not exist before launch.  Its
already-existing parent and SDK file are validated before the reader is even
constructed, then the run directory is created owner-only (0700).  An
interrupted or failed run is deliberately not resumed with a new SDK session,
because pair sequence numbers belong to one reader lifetime; preserve the
partial directory for diagnosis and choose a new directory for the next run.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import math
import os
import stat
import sys
import time
from pathlib import Path


_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "src"))

# This is the only project import allowed before Virdyn Initial().  In
# particular, numpy/Qt/OpenGL and the natural-task fitter stay out of the
# process until the glove SDK is already streaming.
from revo2_control.glove_stream import (  # noqa: E402
    GloveStreamReader,
    PairHistoryOverflowError,
    PairStreamFaultError,
)


DEFAULT_SDK_SO = (
    _REPO / "third_party" / "mhandpro_linux_sdk" / "lib" / "arm64"
    / "libVDMocapSDK_mHandProArm64.so"
)

PHASE_GUIDANCE = {
    "open": "自然张开双手：四指舒适伸直，拇指自然离开掌心，不要用力撑开。",
    "fist": "自然握拳：四指完整弯曲，拇指轻搭在外侧，不要刻意碰某一根指尖。",
    "thumb_index": "双手拇指指腹轻触食指指腹；其余手指保持自然、不要一起捏紧。",
    "thumb_middle": "双手拇指指腹轻触中指指腹；其余手指保持自然。",
    "thumb_ring": "双手拇指指腹轻触无名指指腹；舒适即可，不要强行拉扯。",
    "thumb_pinky": "双手拇指指腹轻触小指指腹；舒适即可，不要强行拉扯。",
    "thumb_palm": "双手拇指指腹轻触掌心中央；其余四指自然伸展。",
}


class GuidedCaptureError(RuntimeError):
    """The current live phase cannot be accepted as loss-free evidence."""


_DIRECTORY_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)
_REGULAR_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
)
_SDK_COPY_CHUNK_BYTES = 1024 * 1024


class _BoundSdkLibrary:
    """One immutable SDK byte snapshot held by a sealed Linux memfd."""

    def __init__(
        self,
        *,
        original_path: Path,
        descriptor: int,
        sha256: str,
        size: int,
        source_device: int,
        source_inode: int,
    ) -> None:
        self.original_path = original_path
        self.descriptor = descriptor
        self.sha256 = sha256
        self.size = size
        self.source_device = source_device
        self.source_inode = source_inode

    @property
    def load_path(self) -> str:
        if self.descriptor < 0:
            raise GuidedCaptureError("SDK byte snapshot is already closed")
        return f"/proc/self/fd/{self.descriptor}"

    def close(self) -> None:
        if self.descriptor >= 0:
            os.close(self.descriptor)
            self.descriptor = -1


def _load_capture_api():
    """Delay geometry imports until after the native SDK has initialized."""
    from revo2_control.skeleton_task_capture import (
        MIN_PHASE_PAIR_COUNT,
        MIN_PHASE_RECV_SPAN_NS,
        SKELETON_TASK_CAPTURE_PHASES,
        SkeletonTaskCaptureError,
        save_phase_capture_diagnostic,
        save_phase_capture,
        write_capture_manifest,
    )
    return (
        MIN_PHASE_PAIR_COUNT,
        MIN_PHASE_RECV_SPAN_NS,
        SKELETON_TASK_CAPTURE_PHASES,
        SkeletonTaskCaptureError,
        save_phase_capture_diagnostic,
        save_phase_capture,
        write_capture_manifest,
    )


def _collect_phase_pairs(
    reader,
    *,
    minimum_count: int,
    minimum_span_ns: int,
    requested_span_ns: int,
    timeout_s: float,
    clock=time.monotonic,
    sleeper=time.sleep,
):
    """Drain every new pair after one exclusive, reader-owned cursor."""
    starting_pair = reader.latest_pair()
    if starting_pair is None:
        raise GuidedCaptureError("还没有收到左右手同一回调中的有效帧")
    cursor = starting_pair.pair_sequence
    collected = []
    deadline = clock() + timeout_s
    required_span = max(minimum_span_ns, requested_span_ns)
    while clock() < deadline:
        new_pairs = reader.pair_history_since(cursor)
        if new_pairs:
            if new_pairs[0].pair_sequence != cursor + 1:
                raise GuidedCaptureError("双手 pair_sequence 出现缺口")
            collected.extend(new_pairs)
            cursor = new_pairs[-1].pair_sequence
        if len(collected) >= minimum_count:
            span = (
                collected[-1].recv_monotonic_ns
                - collected[0].recv_monotonic_ns
            )
            if span >= required_span:
                return tuple(collected)
        sleeper(0.005)
    raise GuidedCaptureError(
        f"超时：只收到 {len(collected)} 对连续双手帧，"
        "请确认两只手套都在线并保持姿势")


def _countdown(seconds: int) -> None:
    for value in range(seconds, 0, -1):
        print(f"  {value} ...", flush=True)
        time.sleep(1.0)
    print("  开始采集，请保持姿势。", flush=True)


def _badmag_summary(pairs) -> dict[str, tuple[int, ...]]:
    """Return configured node indices that reported raw SS_BadMag(4)."""
    return {
        side: tuple(sorted({
            node_index
            for pair in pairs
            for node_index, state in enumerate(
                getattr(getattr(pair, side), "sensor_states"))
            if state == 4
        }))
        for side in ("left", "right")
    }


def _reject_replace_placeholder(value: str, label: str) -> None:
    components = Path(value).parts
    if any(
            component.strip().strip("$<>{}[]()").upper() == "REPLACE"
            for component in components):
        raise GuidedCaptureError(
            f"{label} 仍含 REPLACE 占位；必须填写真实绝对或相对路径")


def _absolute_path(value: str, label: str) -> Path:
    try:
        supplied = os.fspath(value)
    except TypeError as exc:
        raise GuidedCaptureError(f"{label} 必须是路径") from exc
    if isinstance(supplied, bytes):
        supplied = os.fsdecode(supplied)
    return Path(os.path.abspath(supplied))


def _open_existing_directory_without_symlinks(
    path: Path,
    *,
    label: str,
) -> int:
    """Bind every ancestor with openat/O_NOFOLLOW instead of Path checks."""
    absolute = _absolute_path(os.fspath(path), label)
    descriptor = os.open(absolute.anchor, _DIRECTORY_OPEN_FLAGS)
    try:
        for component in absolute.parts[1:]:
            try:
                child = os.open(
                    component, _DIRECTORY_OPEN_FLAGS, dir_fd=descriptor)
            except OSError as exc:
                raise GuidedCaptureError(
                    f"{label} 含符号链接、缺失或非目录祖先: {component!r}") \
                    from exc
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _copy_source_to_sealed_memfd(
    source_descriptor: int,
    source_metadata: os.stat_result,
    *,
    name: str,
) -> tuple[int, str]:
    """Copy one stable source snapshot and seal it against later mutation.

    The deployed SDK was read-only audited on Orin: it has no DT_RPATH or
    DT_RUNPATH and only depends on system libraries, so loading the sealed
    snapshot through ``/proc/self/fd/N`` does not change ``$ORIGIN`` resolution.
    """
    if sys.platform != "linux" or not hasattr(os, "memfd_create"):
        raise GuidedCaptureError(
            "SDK 安全绑定需要 Linux memfd；当前平台不支持，拒绝启动")
    required_fcntl = (
        "F_ADD_SEALS", "F_GET_SEALS", "F_SEAL_SEAL",
        "F_SEAL_SHRINK", "F_SEAL_GROW", "F_SEAL_WRITE",
    )
    if any(not hasattr(fcntl, attribute) for attribute in required_fcntl):
        raise GuidedCaptureError(
            "SDK 安全绑定需要 Linux file seals；当前 Python 不支持")
    flags = getattr(os, "MFD_CLOEXEC", 0) | getattr(
        os, "MFD_ALLOW_SEALING", 0)
    snapshot = os.memfd_create(f"revo2-{name}", flags=flags)
    try:
        digest = hashlib.sha256()
        offset = 0
        while True:
            chunk = os.pread(
                source_descriptor, _SDK_COPY_CHUNK_BYTES, offset)
            if not chunk:
                break
            digest.update(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(snapshot, view)
                if written <= 0:
                    raise OSError("short write while sealing SDK snapshot")
                view = view[written:]
            offset += len(chunk)
        after = os.fstat(source_descriptor)
        identity_before = (
            source_metadata.st_dev,
            source_metadata.st_ino,
            source_metadata.st_size,
            source_metadata.st_mtime_ns,
            source_metadata.st_ctime_ns,
        )
        identity_after = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        )
        if identity_after != identity_before or offset != source_metadata.st_size:
            raise GuidedCaptureError(
                "--sdk-so 在读取时发生变化；拒绝加载不一致字节")
        os.fchmod(snapshot, 0o500)
        seals = (
            fcntl.F_SEAL_SHRINK
            | fcntl.F_SEAL_GROW
            | fcntl.F_SEAL_WRITE
            | fcntl.F_SEAL_SEAL
        )
        fcntl.fcntl(snapshot, fcntl.F_ADD_SEALS, seals)
        if fcntl.fcntl(snapshot, fcntl.F_GET_SEALS) & seals != seals:
            raise GuidedCaptureError("SDK memfd 未能完整加封；拒绝启动")
        return snapshot, digest.hexdigest()
    except BaseException:
        os.close(snapshot)
        raise


def _validate_sdk_library(value: str) -> _BoundSdkLibrary:
    _reject_replace_placeholder(value, "--sdk-so")
    sdk_path = _absolute_path(value, "--sdk-so")
    parent_descriptor = _open_existing_directory_without_symlinks(
        sdk_path.parent, label="--sdk-so")
    try:
        try:
            path_metadata = os.stat(
                sdk_path.name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
        except OSError as exc:
            raise GuidedCaptureError(
                "--sdk-so 必须是已存在的 SDK 普通文件") from exc
        if stat.S_ISLNK(path_metadata.st_mode):
            raise GuidedCaptureError("--sdk-so 不得是符号链接")
        if not stat.S_ISREG(path_metadata.st_mode):
            raise GuidedCaptureError("--sdk-so 必须是已存在的 SDK 普通文件")
        try:
            source_descriptor = os.open(
                sdk_path.name,
                _REGULAR_OPEN_FLAGS,
                dir_fd=parent_descriptor,
            )
        except OSError as exc:
            raise GuidedCaptureError(
                f"--sdk-so 不可读或检查后被替换: {exc}") from exc
        try:
            opened_metadata = os.fstat(source_descriptor)
            if (not stat.S_ISREG(opened_metadata.st_mode)
                    or (opened_metadata.st_dev, opened_metadata.st_ino) != (
                        path_metadata.st_dev, path_metadata.st_ino)):
                raise GuidedCaptureError(
                    "--sdk-so 在检查与打开之间被替换")
            if opened_metadata.st_size <= 0:
                raise GuidedCaptureError("--sdk-so 为空文件")
            try:
                snapshot, digest = _copy_source_to_sealed_memfd(
                    source_descriptor,
                    opened_metadata,
                    name=sdk_path.name,
                )
            except GuidedCaptureError:
                raise
            except OSError as exc:
                raise GuidedCaptureError(
                    f"无法创建不可变 SDK 字节快照: {exc}") from exc
        finally:
            os.close(source_descriptor)
    finally:
        os.close(parent_descriptor)
    return _BoundSdkLibrary(
        original_path=sdk_path,
        descriptor=snapshot,
        sha256=digest,
        size=opened_metadata.st_size,
        source_device=opened_metadata.st_dev,
        source_inode=opened_metadata.st_ino,
    )


def _create_new_output_bound(value: str) -> tuple[Path, int]:
    _reject_replace_placeholder(value, "--out")
    path = _absolute_path(value, "--out")
    parent = path.parent
    parent_descriptor = _open_existing_directory_without_symlinks(
        parent, label="--out 的父目录")
    try:
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=parent_descriptor)
        except FileExistsError as exc:
            raise GuidedCaptureError(
                "--out 必须不存在；失败或中断目录禁止覆盖、续采或复用") \
                from exc
        except OSError as exc:
            raise GuidedCaptureError(
                f"无法以 0700 创建 --out: {exc}") from exc
        output_descriptor = -1
        try:
            created_metadata = os.stat(
                path.name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
            output_descriptor = os.open(
                path.name, _DIRECTORY_OPEN_FLAGS, dir_fd=parent_descriptor)
        except OSError as exc:
            raise GuidedCaptureError(
                "--out 创建后被替换或无法绑定") from exc
        try:
            opened_metadata = os.fstat(output_descriptor)
            if (not stat.S_ISDIR(opened_metadata.st_mode)
                    or (opened_metadata.st_dev, opened_metadata.st_ino) != (
                        created_metadata.st_dev, created_metadata.st_ino)):
                raise GuidedCaptureError("--out 创建后目录 inode 发生替换")
            os.fchmod(output_descriptor, 0o700)
            mode = stat.S_IMODE(os.fstat(output_descriptor).st_mode)
            if mode != 0o700:
                raise GuidedCaptureError(
                    f"--out 未能安全创建为 0700 目录（实际 mode={mode:04o}）")
            # Persist both the private directory metadata and its new entry in
            # the already-bound parent before any SDK/device initialization.
            os.fsync(output_descriptor)
            os.fsync(parent_descriptor)
            return path, output_descriptor
        except BaseException:
            os.close(output_descriptor)
            raise
    finally:
        os.close(parent_descriptor)


def _create_new_output(value: str) -> Path:
    """Compatibility helper used by tests; main retains the bound fd instead."""
    path, descriptor = _create_new_output_bound(value)
    os.close(descriptor)
    return path


def _prepare_capture_paths(
    output_value: str,
    sdk_value: str,
) -> tuple[Path, int, _BoundSdkLibrary]:
    """Validate every user-controlled path and create output before SDK use."""
    sdk_binding = _validate_sdk_library(sdk_value)
    try:
        output_path, output_descriptor = _create_new_output_bound(output_value)
    except BaseException:
        sdk_binding.close()
        raise
    return output_path, output_descriptor, sdk_binding


def _forbidden_heavy_modules() -> list[str]:
    return [
        name for name in ("numpy", "pyqtgraph", "PyQt5", "PySide6", "OpenGL")
        if name in sys.modules
    ]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", required=True,
        help="新的原始校准采集目录；不会自动选择或覆盖目录",
    )
    parser.add_argument(
        "--sdk-so", default=str(DEFAULT_SDK_SO),
        help="Virdyn mHand Pro ARM64 SDK shared library",
    )
    parser.add_argument(
        "--capture-span-seconds", type=float, default=1.2,
        help="每个稳定姿势至少保存的接收时间跨度（默认 1.2 秒）",
    )
    parser.add_argument(
        "--phase-timeout-seconds", type=float, default=8.0,
        help="开始采集后等待连续双手帧的超时（默认 8 秒）",
    )
    parser.add_argument(
        "--countdown-seconds", type=int, default=3,
        help="按回车确认姿势后的倒计时（默认 3 秒）",
    )
    parser.add_argument(
        "--pair-history-capacity", type=int, default=600,
        help="SDK 双手原子帧环容量（默认 600，约 10 秒）",
    )
    return parser


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if (not isinstance(args.capture_span_seconds, float)
            or not math.isfinite(args.capture_span_seconds)
            or args.capture_span_seconds < 0.8):
        print("[capture] REFUSING: --capture-span-seconds 必须 >= 0.8",
              file=sys.stderr)
        return 2
    if (not math.isfinite(args.phase_timeout_seconds)
            or args.phase_timeout_seconds <= args.capture_span_seconds):
        print("[capture] REFUSING: phase timeout 必须大于 capture span",
              file=sys.stderr)
        return 2
    if args.countdown_seconds < 0:
        print("[capture] REFUSING: countdown 必须非负", file=sys.stderr)
        return 2
    if args.pair_history_capacity <= 0:
        print("[capture] REFUSING: pair history capacity 必须为正整数",
              file=sys.stderr)
        return 2

    forbidden = _forbidden_heavy_modules()
    if forbidden:
        print(
            "[capture] REFUSING: Virdyn Initial 前已加载重型模块: "
            + ", ".join(forbidden), file=sys.stderr)
        return 2

    try:
        output, output_descriptor, sdk_binding = _prepare_capture_paths(
            args.out, args.sdk_so)
    except GuidedCaptureError as exc:
        print(f"[capture] REFUSING: {exc}", file=sys.stderr)
        return 2

    reader = None
    print("[capture] 只采集双手套原始骨架；不会连接或移动 G1/Revo2。")
    try:
        reader = GloveStreamReader(
            sdk_binding.load_path,
            pair_history_capacity=args.pair_history_capacity,
        )
        state = reader.start()
        if state != 3:
            raise GuidedCaptureError(
                f"需要左右两只手套，SDK connect state={state}（应为 3）")
        (
            minimum_count,
            minimum_span_ns,
            phases,
            capture_error,
            save_diagnostic,
            save_phase,
            write_manifest,
        ) = _load_capture_api()
        print("[capture] 左右手套均在线。每个姿势都必须双手同时完成。")
        for index, phase in enumerate(phases, start=1):
            print(f"\n[{index}/{len(phases)}] {phase}")
            print("  " + PHASE_GUIDANCE[phase])
            answer = input("  做好并稳定后按 Enter；输入 q 后 Enter 安全退出: ")
            if answer.strip().lower() == "q":
                raise KeyboardInterrupt
            _countdown(args.countdown_seconds)
            pairs = _collect_phase_pairs(
                reader,
                minimum_count=minimum_count,
                minimum_span_ns=minimum_span_ns,
                requested_span_ns=int(
                    args.capture_span_seconds * 1_000_000_000),
                timeout_s=args.phase_timeout_seconds,
            )
            try:
                path = save_phase(
                    output,
                    phase,
                    pairs,
                    directory_fd=output_descriptor,
                )
            except capture_error as validation_exc:
                diagnostic_path = save_diagnostic(
                    output,
                    phase,
                    pairs,
                    validation_exc,
                    directory_fd=output_descriptor,
                )
                print(
                    "  姿势证据校验失败；质量诊断已独立保存（不会进入 "
                    f"phase/manifest）-> {diagnostic_path.name}",
                    file=sys.stderr,
                )
                raise
            span_s = (
                pairs[-1].recv_monotonic_ns
                - pairs[0].recv_monotonic_ns
            ) / 1_000_000_000
            print(
                f"  已保存 {len(pairs)} 对连续双手帧 / {span_s:.3f}s -> "
                f"{path.name}")
            badmag = _badmag_summary(pairs)
            if badmag["left"] or badmag["right"]:
                print(
                    "  质量警告：原始 SS_BadMag 已保留；四元数、骨架和"
                    "相邻帧连续性门均通过。"
                    f" left={list(badmag['left'])}"
                    f" right={list(badmag['right'])}",
                    flush=True,
                )
        manifest_path, digest = write_manifest(
            output, directory_fd=output_descriptor)
        print(f"\n[capture] COMPLETE: {manifest_path}")
        print(f"[capture] raw_capture_sha256={digest}")
        print("[capture] 现在先退出 SDK，再用离线拟合脚本；本工具没有发控制指令。")
        return 0
    except KeyboardInterrupt:
        print("\n[capture] 已停止。现有原始文件保留，不删除、不压缩时间。")
        return 130
    except (GuidedCaptureError, PairHistoryOverflowError,
            EOFError,
            PairStreamFaultError, ValueError, OSError) as exc:
        print(f"\n[capture] FAILED CLOSED: {exc}", file=sys.stderr)
        print("[capture] 现有原始文件保留；请使用新的 --out 重新完整采集。",
              file=sys.stderr)
        return 1
    finally:
        try:
            if reader is not None:
                reader.stop()
        finally:
            os.close(output_descriptor)
            sdk_binding.close()


if __name__ == "__main__":
    raise SystemExit(main())
