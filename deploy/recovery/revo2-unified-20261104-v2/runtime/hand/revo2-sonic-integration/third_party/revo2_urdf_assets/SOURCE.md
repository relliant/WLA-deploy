# Revo2 URDF assets (vendored)

Upstream: BrainCo's public Revo2 URDF Description (ROS2) package, distributed at

    https://brainco-common-public.oss-cn-hangzhou.aliyuncs.com/web-config/docs-sdk/Revo2_URDF%20Description_ROS2.zip

Contents under \evo2_description/\ are the unzipped \evo2_description\ ROS2
package (URDF + STL meshes + RViz config + the upstream README). Vendored here
because the viz / FK / mesh-render code parses it at runtime; before vendoring
it lived under /tmp/revo2_assets/ which got wiped on every Orin reboot, taking
~40 of our tests down with it on a fresh boot.

To refresh: re-download the zip from the URL above, unzip its \evo2_description\
directory into \	hird_party/revo2_urdf_assets/\, and drop any upstream \.git\,
\.docker\, \.gitignore\ inside.
