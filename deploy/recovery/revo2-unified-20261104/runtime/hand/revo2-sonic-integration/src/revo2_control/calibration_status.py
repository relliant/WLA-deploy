"""Pure formatting for glove/Revo2 calibration progress text."""
from __future__ import annotations


V_HINT = "V=记录 '拇指根部横扫对掌 (少弯曲)'"
B_HINT = "B=记录 '拇指弯 (向掌心卷, 不外扫)'"
G_HINT = "G=记录 '握拳 (4 指蜷缩, 拇指放外侧或自然伸直)'"


def calibration_tag(calibration, status: str = "") -> str:
    """Return the one-line calibration progress string used in the Revo2 HUD."""
    has_r = calibration.has_rest
    has_v = calibration.has_full_opposition
    has_b = calibration.has_thumb_bend
    has_g = calibration.has_full_fist

    if has_r and has_v and has_b and has_g:
        tag = "校准: rest+full+bend+fist ✓  (Shift+R 重置)"
    elif not has_r:
        tag = "校准: 未 — C=记录 'rest 平摆',{},{},{}".format(
            V_HINT, B_HINT, G_HINT)
    else:
        todo = []
        if not has_v:
            todo.append(V_HINT)
        if not has_b:
            todo.append(B_HINT)
        if not has_g:
            todo.append(G_HINT)
        done = ["rest"]
        if has_v:
            done.append("full")
        if has_b:
            done.append("bend")
        if has_g:
            done.append("fist")
        tag = "校准: {} ✓  {}".format("+".join(done), ",".join(todo))
    if getattr(calibration, "has_pinch", False):
        tag = "{}  | 捏合 ✓ (N 重记)".format(tag)
    else:
        tag = "{}  | N=记录捏合基准(可选)".format(tag)
    if status:
        tag = "{}  | {}".format(tag, status)
    return tag


def persist_calibration_status(calibration, path, *, save_func,
                               success_status: str,
                               failure_prefix: str):
    """Save calibration and return ``(ok, status_text)`` for GUI handlers."""
    try:
        save_func(calibration, path)
    except Exception as exc:
        return False, "{}: {}".format(failure_prefix, exc)
    return True, success_status
