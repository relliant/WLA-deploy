"""Observation status helpers for examples/glove_viz.py."""

from revo2_control.force_viz import format_force_visual_status
from revo2_control.hand import format_hand_observation


def latest_hand_observation(driver=None, observer=None):
    if driver is not None:
        latest = getattr(driver, "latest_observation", None)
        return latest() if latest is not None else None
    if observer is not None:
        latest = getattr(observer, "latest_observation", None)
        return latest() if latest is not None else None
    return None


def hand_observation_text(driver=None, observer=None):
    """Return HUD-ready observation text with connection/error state."""
    obs = latest_hand_observation(driver=driver, observer=observer)
    if obs is not None:
        return format_force_visual_status(obs)
    if driver is not None:
        if driver.error is not None:
            return "触觉/力观测: 驱动连接错误 {}".format(driver.error)
        return "触觉/力观测: {}".format(
            "等待数据" if driver.connected else "连接中")
    if observer is not None:
        if observer.error is not None:
            return "触觉/力观测: 观测连接错误 {}".format(observer.error)
        return "触觉/力观测: {}".format(
            "等待数据" if observer.connected else "连接中")
    return format_hand_observation(None)
