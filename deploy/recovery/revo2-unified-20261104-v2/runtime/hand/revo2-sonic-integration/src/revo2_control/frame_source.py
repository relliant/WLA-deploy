"""GUI-independent frame source factory for glove visualization tools."""

from .glove_stream import GloveStreamReader, ReplayFrameSource


DEFAULT_MHAND_SO = (
    "third_party/mhandpro_linux_sdk/lib/arm64/"
    "libVDMocapSDK_mHandProArm64.so"
)


def build_frame_source(args, so=DEFAULT_MHAND_SO, *, enforce_pair_gap=True):
    """Build a live or replay glove frame source from parsed CLI args."""
    if getattr(args, "replay", None):
        return ReplayFrameSource(
            args.replay,
            speed=getattr(args, "speed", 1.0),
            loop=getattr(args, "loop", False),
        )
    # ``--sdk-so`` lets clean/checksummed deployments inject the vendor SDK
    # from an external asset directory.  ``so`` remains the legacy default so
    # existing callers and in-repo developer checkouts behave unchanged.
    live_so = getattr(args, "sdk_so", None) or so
    return GloveStreamReader(live_so, enforce_pair_gap=enforce_pair_gap)
