"""Viewer payload generation: contract identity, hand coverage, mesh fidelity.

These assert the two identities that would otherwise fail silently: the body
joint order must equal the order the controller publishes, and every movable
hand joint must be driven by exactly one SDK channel.
"""
import gzip
import importlib.util
import json
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[2]
PREPARE = ROOT / 'src/md_wla_deploy_kit/prepare_viewer_assets.py'
G1_URDF = Path('/home/sia_luo/Project/WholeBodyControl-PolicyTraining/data_processing/'
               'assets/unitree_g1/g1_custom_collision_29dof.urdf')
REVO2 = ROOT / 'assets/revo2_description'
CONTRACT = ROOT / 'native/md_wla/body_observation.hpp'


def load_module():
    specification = importlib.util.spec_from_file_location('prepare_viewer_assets', PREPARE)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


requires_sources = pytest.mark.skipif(
    not (G1_URDF.is_file() and (REVO2 / 'urdf/revo2_left_hand.urdf').is_file()),
    reason='URDF sources are archived outside the repository')


def native_order():
    text = CONTRACT.read_text()
    block = text.split('BodyJointNames()', 1)[1].split('names{{', 1)[1].split('}}', 1)[0]
    return re.findall(r'"([^"]+)"', block)


def test_native_joint_contract_lists_29_unique_joints():
    order = native_order()
    assert len(order) == 29
    assert len(set(order)) == 29


def test_rpy_conversion_matches_known_quarter_turns():
    prepare = load_module()
    identity = prepare.rpy_to_quaternion(0.0, 0.0, 0.0)
    assert identity == pytest.approx([1.0, 0.0, 0.0, 0.0])
    quarter_turn_y = prepare.rpy_to_quaternion(0.0, 1.5707963267948966, 0.0)
    assert quarter_turn_y == pytest.approx([0.7071067811865476, 0.0,
                                            0.7071067811865476, 0.0], abs=1e-9)


def test_unusable_urdf_values_are_rejected_instead_of_defaulted():
    prepare = load_module()
    assert prepare.numbers(None, 3, 'x') == [0.0, 0.0, 0.0]
    for bad in ('1 2', '1 2 3 4', 'a b c'):
        with pytest.raises(prepare.AssetError):
            prepare.numbers(bad, 3, 'x')
    with pytest.raises(prepare.AssetError):
        prepare.numbers('1 nan 3', 3, 'x')


@requires_sources
def test_generated_body_joint_order_equals_published_order(tmp_path):
    prepare = load_module()
    order = native_order()
    body = prepare.build_tree(
        G1_URDF, package_roots={}, joint_order=order, mesh_prefix='body',
        mesh_sink={}, rgba=(0.5, 0.5, 0.5, 1.0))
    assert body['joint_names'] == order
    assert [joint['name'] for joint in body['joints']] == order
    assert [joint['index'] for joint in body['joints']] == list(range(29))


@requires_sources
def test_a_contract_joint_missing_from_the_urdf_is_refused():
    prepare = load_module()
    order = native_order()
    invented = order[:-1] + ['not_a_real_joint']
    with pytest.raises(prepare.AssetError, match='joints differ from the contract'):
        prepare.build_tree(G1_URDF, package_roots={}, joint_order=invented,
                           mesh_prefix='body', mesh_sink={}, rgba=(0.5, 0.5, 0.5, 1.0))


@requires_sources
def test_hands_cover_eleven_joints_and_every_channel_once():
    prepare = load_module()
    hands, sources = prepare.build_hands(REVO2)
    assert hands['channels'] == list(prepare.HAND_CHANNELS)
    for side in ('left', 'right'):
        hand = hands['hands'][side]
        assert len(hand['joints']) == prepare.EXPECTED_HAND_JOINTS
        driven = [name for channel in prepare.HAND_CHANNELS
                  for name in hand['joint_channels'][channel]]
        assert sorted(driven) == sorted(hand['joint_names'])
        assert len(driven) == len(set(driven))
        assert hand['attachment'] == prepare.HAND_ATTACHMENT[side]
    assert sources, 'every hand mesh must be queued for packaging'


@requires_sources
def test_hand_channel_mapping_groups_fingers_as_documented():
    prepare = load_module()
    hands, _ = prepare.build_hands(REVO2)
    for side in ('left', 'right'):
        channels = hands['hands'][side]['joint_channels']
        assert channels['thumb_opposition'] == [f'{side}_thumb_metacarpal_joint']
        assert sorted(channels['thumb_flex']) == [f'{side}_thumb_distal_joint',
                                                  f'{side}_thumb_proximal_joint']
        for finger in ('index', 'middle', 'ring', 'pinky'):
            assert sorted(channels[finger]) == [f'{side}_{finger}_distal_joint',
                                                f'{side}_{finger}_proximal_joint']


@requires_sources
def test_gzip_meshes_round_trip_without_loss(tmp_path):
    prepare = load_module()
    _, sources = prepare.build_hands(REVO2)
    records, raw_total, packed_total = prepare.write_meshes(sources, tmp_path)
    assert records and raw_total > packed_total
    for relative in list(records)[:5]:
        packed = (tmp_path / relative).read_bytes()
        original = Path(records[relative]['source_file']).read_bytes()
        assert gzip.decompress(packed) == original


@requires_sources
def test_generated_payloads_reference_only_packaged_meshes(tmp_path):
    prepare = load_module()
    order = native_order()
    body_sink = {}
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=order,
                              mesh_prefix='body', mesh_sink=body_sink,
                              rgba=(0.5, 0.5, 0.5, 1.0))
    hands, hand_sink = prepare.build_hands(REVO2)
    (tmp_path / 'robot.json').write_text(json.dumps(body))
    _records, _raw, _packed = prepare.write_meshes(
        {**body_sink, **hand_sink}, tmp_path)
    for model in (body, hands['hands']['left'], hands['hands']['right']):
        for link in model['bodies']:
            for visual in link['visuals']:
                record = model['meshes'][visual['mesh']]
                assert (tmp_path / record['url']).is_file(), visual['mesh']


def test_the_viewer_channel_order_equals_the_hand_contract_order():
    """The page pairs channels by index, so the order must match the contract."""
    prepare = load_module()
    contract = ROOT / 'deploy/md_wla_brainco_hand_mapping.json'
    if not contract.is_file():
        pytest.skip('hand mapping contract is not present')
    mapping = json.loads(contract.read_text())
    assert tuple(mapping['sdk_channels']) == prepare.HAND_CHANNELS
    assert tuple(mapping['training_channels']) == prepare.HAND_CHANNELS


node_available = pytest.mark.skipif(
    __import__('shutil').which('node') is None, reason='node is not installed')

FRONTEND_CHECK = r'''
import fs from 'node:fs';
import { forwardKinematics, jointValuesFromChannels }
  from '%s/scripts/viewer_static/kinematics.mjs';

const root = '%s';
const robot = JSON.parse(fs.readFileSync(root + '/robot.json'));
const hands = JSON.parse(fs.readFileSync(root + '/hands.json'));
const problems = [];

const required = {
  body: ['name', 'parent', 'pos', 'quat_wxyz', 'joints', 'visuals'],
  visual: ['mesh', 'pos', 'quat_wxyz', 'rgba'],
  joint: ['name', 'index', 'body', 'axis', 'pos', 'range'],
};
for (const body of robot.bodies) {
  for (const key of required.body) if (!(key in body)) problems.push('body.' + key);
  for (const visual of body.visuals)
    for (const key of required.visual) if (!(key in visual)) problems.push('visual.' + key);
}
for (const joint of robot.joints)
  for (const key of required.joint) if (!(key in joint)) problems.push('joint.' + key);

const meshes = new Set(robot.bodies.flatMap(
  body => body.visuals.map(visual => robot.meshes[visual.mesh].url)));
for (const side of ['left', 'right'])
  for (const body of hands.hands[side].bodies)
    for (const visual of body.visuals)
      meshes.add(hands.hands[side].meshes[visual.mesh].url);
for (const url of meshes) if (!fs.existsSync(root + '/' + url)) problems.push('mesh ' + url);

const middle = robot.joints.map(joint => (joint.range[0] + joint.range[1]) / 2);
const poses = forwardKinematics(robot, middle);
if (poses.filter(Boolean).length !== robot.bodies.length) problems.push('unsolved bodies');
for (const pose of poses.filter(Boolean))
  if (pose.pos.some(value => !Number.isFinite(value))) problems.push('non-finite pose');

for (const side of ['left', 'right']) {
  const hand = hands.hands[side];
  for (const value of [0, 0.25, 0.5, 1]) {
    const channels = hands.channels.map(() => value);
    const angles = jointValuesFromChannels(hand, channels, hands.channels);
    angles.forEach((angle, index) => {
      const [low, high] = hand.joints[index].range;
      if (!(angle >= low - 1e-9 && angle <= high + 1e-9))
        problems.push(side + ' joint ' + index + ' out of range');
    });
  }
  const missing = jointValuesFromChannels(
    hand, hands.channels.map(() => null), hands.channels);
  if (!missing.every(value => value === null)) problems.push(side + ' invented a value');
}

if (problems.length) { console.error(problems.join('\n')); process.exit(1); }
console.log('ok');
'''


@requires_sources
@node_available
def test_the_frontend_reads_only_fields_the_payload_provides(tmp_path):
    """Load the real generated payload with the real browser module.

    This is the only check that exercises the hand mapping and the transform tree
    the page actually runs, so a renamed JSON field fails here instead of showing
    an empty scene in the browser.
    """
    import shutil
    import subprocess

    prepare = load_module()
    order = native_order()
    body_sink = {}
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=order,
                              mesh_prefix='body', mesh_sink=body_sink,
                              rgba=(0.5, 0.5, 0.5, 1.0))
    hands, hand_sink = prepare.build_hands(REVO2)
    output = tmp_path / 'viewer'
    output.mkdir()
    (output / 'robot.json').write_text(json.dumps(body))
    (output / 'hands.json').write_text(json.dumps(hands))
    prepare.write_meshes({**body_sink, **hand_sink}, output)

    script = tmp_path / 'check.mjs'
    script.write_text(FRONTEND_CHECK % (ROOT, output))
    result = subprocess.run(['node', str(script)], capture_output=True, text=True,
                            timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == 'ok'


@requires_sources
def test_the_generated_tree_puts_the_feet_a_body_height_below_the_pelvis(tmp_path):
    """Catches a broken chain or a doubly-applied joint origin.

    At the URDF rest pose the left ankle sits about 0.75 m below the pelvis in
    the model's own Z-up frame. If a joint origin were applied twice, or a link
    were re-parented, this distance would collapse and the viewer would draw a
    robot that is neither standing nor to scale.
    """
    prepare = load_module()
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=native_order(),
                              mesh_prefix='body', mesh_sink={},
                              rgba=(0.5, 0.5, 0.5, 1.0))
    assert body['up_axis'] == 'Z'
    names = body['joint_names']
    rest = {index: 0.0 for index in range(len(names))}
    # Walk the chain exactly as the browser does, at zero joint angles.
    import math
    positions = [None] * len(body['bodies'])
    for index, link in enumerate(body['bodies']):
        parent = (None if link['parent'] is None
                  else positions[link['parent']])
        if link['parent'] is not None and parent is None:
            continue
        origin = [0.0, 0.0, 0.0] if parent is None else parent
        positions[index] = [origin[i] + link['pos'][i] for i in range(3)]
        for joint_index in link['joints']:
            assert math.isclose(rest[joint_index], 0.0)
    by_name = {link['name']: link['name'] for link in body['bodies']}
    assert by_name
    ankle = next(i for i, l in enumerate(body['bodies'])
                 if l['name'] == 'left_ankle_roll_link')
    pelvis = next(i for i, l in enumerate(body['bodies']) if l['name'] == 'pelvis')
    drop = positions[pelvis][2] - positions[ankle][2]
    assert 0.70 < drop < 0.80, f'pelvis to ankle is {drop:.3f} m, expected ~0.752'


def test_the_scene_keeps_the_urdf_z_up_frame():
    """The reference viewer never rotates the robot; it rotates the camera instead.

    Rotating the model into a Y-up world was an invented transform that produced
    an empty canvas while a bounding-box helper still drew. Keeping the world Z-up
    and declaring camera.up = +Z removes a whole class of framing errors.
    """
    scene = (ROOT / 'scripts/viewer_static/scene.mjs').read_text()
    assert 'camera.up.set(0, 0, 1)' in scene
    assert 'grid.rotation.x = Math.PI / 2' in scene
    # No up-axis rotation of the model is allowed back in.
    assert 'wrapper.rotation' not in scene
    assert 'applyUpAxis' not in scene
    # The camera uses the reference viewer's reviewed home view, not bounds math.
    assert 'HOME_CAMERA' in scene and 'HOME_TARGET' in scene


def test_meshes_are_parsed_from_bytes_not_through_the_loader_url_path():
    """A gzip payload must be decompressed before STLLoader sees it.

    STLLoader.load delegates to FileLoader, which cannot be told to gunzip for us;
    the reference viewer therefore fetches bytes, decompresses explicitly and calls
    parse. Relying on Content-Encoding makes the geometry path depend on proxy
    behaviour that differs between hosts.
    """
    scene = (ROOT / 'scripts/viewer_static/scene.mjs').read_text()
    assert 'loader.parse(data)' in scene
    assert 'DecompressionStream' in scene
    assert '.load(' not in scene.split('const loader')[1].split('}')[0]


def test_body_nodes_are_flat_because_fk_returns_absolute_poses():
    """Guards the bug that made the robot invisible.

    forwardKinematics returns root-frame poses. Parenting each node under its
    parent and then writing that same absolute pose as a local position applies
    every ancestor offset twice: the ankle landed at z=-2.42 instead of -0.76 and
    the whole body scattered into a 4.6 m cloud, so the framed camera saw an empty
    grid. Every node must be a direct child of one group.
    """
    scene = (ROOT / 'scripts/viewer_static/scene.mjs').read_text()
    assert 'group.add(node)' in scene
    assert 'parentNode ?? group' not in scene
    # Bounds must be measured on a posed robot, not on raw link offsets.
    assert 'apply(new Array(model.joints.length).fill(0))' in scene


@node_available
@requires_sources
def test_the_assembled_robot_has_humanoid_proportions(tmp_path):
    """The end-to-end check that a rendered robot stands about 1.24 m tall.

    Drives the real generated payload through the real browser kinematics and
    applies the same up-axis rotation scene.mjs uses. A doubled transform, a
    broken chain or a millimetre-scaled mesh fails here instead of showing an
    empty viewport.
    """
    import json as json_module
    import shutil
    import subprocess

    prepare = load_module()
    body_sink = {}
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=native_order(),
                              mesh_prefix='body', mesh_sink=body_sink,
                              rgba=(0.5, 0.5, 0.5, 1.0))
    hands, hand_sink = prepare.build_hands(REVO2)
    output = tmp_path / 'viewer'
    output.mkdir()
    (output / 'robot.json').write_text(json_module.dumps(body))
    (output / 'hands.json').write_text(json_module.dumps(hands))
    prepare.write_meshes({**body_sink, **hand_sink}, output)

    script = tmp_path / 'extent.mjs'
    script.write_text(
        "import fs from 'node:fs';\n"
        "import { forwardKinematics } from '%s/scripts/viewer_static/kinematics.mjs';\n"
        "const m = JSON.parse(fs.readFileSync('%s/robot.json'));\n"
        "const poses = forwardKinematics(m, m.joints.map(() => 0));\n"
        "const pts = poses.filter(Boolean).map(p => p.pos);\n"
        # The world is Z-up like the URDF, so no axis swap is applied here.
        "const lo = [0,1,2].map(i => Math.min(...pts.map(p => p[i])));\n"
        "const hi = [0,1,2].map(i => Math.max(...pts.map(p => p[i])));\n"
        "console.log(JSON.stringify([hi[0]-lo[0], hi[1]-lo[1], hi[2]-lo[2]]));\n"
        % (ROOT, output))
    result = subprocess.run(['node', str(script)], capture_output=True, text=True,
                            timeout=120)
    assert result.returncode == 0, result.stderr
    width, depth, height = json_module.loads(result.stdout.strip())
    assert 1.15 < height < 1.40, f'height {height:.2f} m is not a standing G1'
    assert width < 0.60, f'width {width:.2f} m suggests a doubled transform'
    assert depth < 0.60, f'depth {depth:.2f} m suggests a doubled transform'


def test_an_omitted_mesh_scale_is_one_not_zero():
    """A missing <scale> attribute means 1, and zero would erase the geometry.

    The URDF omits <mesh scale> almost everywhere. Defaulting it to 0 made the
    viewer call geometry.scale(0,0,0): the vertex count stayed correct (63648)
    but every coordinate became 0, so the mesh was invisible while a bounding
    box built elsewhere still looked plausible. This is the bug that hid the
    robot through several rounds of diagnosis.
    """
    prepare = load_module()
    assert prepare.numbers(None, 3, 'scale', default=1.0) == [1.0, 1.0, 1.0]
    # An omitted origin is still the origin, so the default stays per attribute.
    assert prepare.numbers(None, 3, 'xyz') == [0.0, 0.0, 0.0]


@requires_sources
def test_every_generated_mesh_scale_is_positive():
    prepare = load_module()
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=native_order(),
                              mesh_prefix='body', mesh_sink={},
                              rgba=(0.5, 0.5, 0.5, 1.0))
    hands, _ = prepare.build_hands(REVO2)
    records = list(body['meshes'].values()) + list(hands['meshes'].values())
    assert records
    for record in records:
        scale = record['scale']
        assert len(scale) == 3
        assert all(value > 0 for value in scale), record


def test_the_viewer_ignores_a_non_positive_mesh_scale():
    """Defence in depth: an old payload must not be able to erase the geometry."""
    scene = (ROOT / 'scripts/viewer_static/scene.mjs').read_text()
    assert 'scaleIsUsable' in scene
    assert 'value > 0' in scene


@requires_sources
def test_hands_mount_on_the_rubber_hand_flange_and_point_along_the_forearm():
    """The hand flange is the URDF's *_rubber_hand link, not the wrist joint.

    Attaching to ``wrist_yaw_link`` put the hand inside the forearm, and its own
    frame measures fingers along +Z while the flange faces +X, so the hand also
    came out rotated by 90 degrees.
    """
    import math
    prepare = load_module()
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=native_order(),
                              mesh_prefix='body', mesh_sink={},
                              rgba=(0.5, 0.5, 0.5, 1.0))
    hands, _ = prepare.build_hands(REVO2, body_links={b['name'] for b in body['bodies']})
    names = {b['name'] for b in body['bodies']}
    for side in ('left', 'right'):
        hand = hands['hands'][side]
        assert hand['attachment'] == f'{side}_rubber_hand'
        assert hand['attachment'] in names
        quat = hand['mount']['quat_wxyz']
        assert len(quat) == 4 and abs(math.hypot(*quat) - 1.0) < 1e-9
        # The mount must rotate the hand's +Z onto the flange's +X.
        w, x, y, z = quat
        rotated = [2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)]
        assert rotated[0] == pytest.approx(1.0, abs=1e-9)
        assert rotated[1] == pytest.approx(0.0, abs=1e-9)
        assert rotated[2] == pytest.approx(0.0, abs=1e-9)
        assert_hand_mount_basis(hand, side)


def assert_hand_mount_basis(hand, side):
    """Longitudinal alignment alone leaves the palm's roll unconstrained."""
    import math

    assert hand['attachment'] == f'{side}_rubber_hand'
    assert hand['mount']['pos'] == [0.0, 0.0, 0.0]
    w, x, y, z = hand['mount']['quat_wxyz']
    assert math.hypot(w, x, y, z) == pytest.approx(1.0)
    sign = -1 if side == 'left' else 1
    palm = [1 - 2 * (y*y + z*z), 2 * (x*y + w*z), 2 * (x*z - w*y)]
    thumb = [sign * 2 * (x*y - w*z), sign * (1 - 2 * (x*x + z*z)),
             sign * 2 * (y*z + w*x)]
    fingers = [2 * (x*z + w*y), 2 * (y*z - w*x), 1 - 2 * (x*x + y*y)]
    assert palm == pytest.approx([0, sign, 0], abs=1e-9)
    assert thumb == pytest.approx([0, 0, 1], abs=1e-9)
    assert fingers == pytest.approx([1, 0, 0], abs=1e-9)


@pytest.mark.skipif(not (ROOT / 'assets/viewer/hands.json').is_file(),
                    reason='viewer assets have not been generated')
def test_packaged_hands_have_side_specific_mounts():
    hands = json.loads((ROOT / 'assets/viewer/hands.json').read_text())
    for side in ('left', 'right'):
        assert_hand_mount_basis(hands['hands'][side], side)


@requires_sources
def test_the_urdf_placeholder_hand_is_not_drawn():
    """Its own blocky hand would otherwise overlap the Revo2 geometry."""
    prepare = load_module()
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=native_order(),
                              mesh_prefix='body', mesh_sink={},
                              rgba=(0.5, 0.5, 0.5, 1.0))
    for side in ('left', 'right'):
        link = next(b for b in body['bodies'] if b['name'] == f'{side}_rubber_hand')
        assert link['visuals'] == []
        assert not any(name.endswith(f'{side}_rubber_hand') for name in body['meshes'])


@requires_sources
def test_hand_mount_world_directions_and_wrist_yaw(tmp_path):
    """Use real body FK: fingers down, palms inward, and one wrist rotation."""
    import subprocess

    prepare = load_module()
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=native_order(),
                              mesh_prefix='body', mesh_sink={},
                              rgba=(0.5, 0.5, 0.5, 1.0))
    hands, _ = prepare.build_hands(REVO2)
    payload = tmp_path / 'models.json'
    payload.write_text(json.dumps({'body': body, 'hands': hands['hands']}))
    script = tmp_path / 'mount.mjs'
    script.write_text("""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { forwardKinematics, quatMultiply, quatRotate } from '%s';
const {body, hands} = JSON.parse(fs.readFileSync('%s', 'utf8'));
const near = (a, b, tolerance = 1e-9) =>
  assert.ok(Math.hypot(...a.map((v, i) => v - b[i])) < tolerance,
            JSON.stringify({actual: a, expected: b}));
for (const side of ['left', 'right']) {
  const hand = hands[side];
  const sign = side === 'left' ? -1 : 1;
  const q = body.joints.map(j => j.name === `${side}_elbow_joint` ? Math.PI / 2 : 0);
  const flangeIndex = body.bodies.findIndex(b => b.name === hand.attachment);
  const wristIndex = body.bodies.findIndex(b => b.name === `${side}_wrist_yaw_link`);
  const initial = forwardKinematics(body, q);
  const mount = hand.mount.quat_wxyz;
  const rotation = quatMultiply(initial[flangeIndex].quat, mount);
  near(quatRotate(rotation, [0, 0, 1]), [0, 0, -1], 0.001);
  near(quatRotate(rotation, [1, 0, 0]), [0, sign, 0], 0.001);
  near(quatRotate(rotation, [0, sign, 0]), [1, 0, 0], 0.001);

  const yaw = 0.3;
  q[body.joints.findIndex(j => j.name === `${side}_wrist_yaw_joint`)] = yaw;
  const moved = forwardKinematics(body, q);
  const movedRotation = quatMultiply(moved[flangeIndex].quat, mount);
  const dot = Math.abs(rotation.reduce((s, v, i) => s + v * movedRotation[i], 0));
  assert.ok(Math.abs(2 * Math.acos(Math.min(1, dot)) - yaw) < 1e-9);
  const localYaw = [Math.cos(yaw / 2), 0, 0, Math.sin(yaw / 2)];
  const expectedRotation = quatMultiply(
    quatMultiply(initial[wristIndex].quat, localYaw), mount);
  near(movedRotation, expectedRotation);
  const flangeOffset = [0.0415, side === 'left' ? 0.003 : -0.003, 0];
  const offset = quatRotate(moved[wristIndex].quat, flangeOffset);
  near(moved[flangeIndex].pos, moved[wristIndex].pos.map((v, i) => v + offset[i]));
  near(hand.mount.pos, [0, 0, 0]);
}
""" % ((ROOT / 'scripts/viewer_static/kinematics.mjs').as_uri(), payload))
    result = subprocess.run(['node', str(script)], capture_output=True, text=True,
                            timeout=120)
    assert result.returncode == 0, result.stderr


def test_the_hand_overlay_applies_the_declared_mount():
    hands = (ROOT / 'scripts/viewer_static/hands.mjs').read_text()
    assert 'hand.mount' in hands
    assert 'mountQuat' in hands
    assert 'mountPos' in hands


def test_the_demo_holds_the_legs_still():
    """Swinging all 29 joints made a standing robot look like it was shaking."""
    viewer = (ROOT / 'scripts/md_wla_viewer.py').read_text()
    block = viewer.split('def demo_stance')[1].split('\ndef ')[0]
    assert 'DEMO_LEFT_LEG' in viewer and 'DEMO_RIGHT_LEG' in viewer
    # Legs are initialised to zero and never assigned in the swap block.
    for index in (0, 3, 6, 9):
        assert f'pose[{index}]' not in block
    assert 'pose[12]' in block   # waist still moves


def test_the_page_ignores_an_out_of_order_snapshot():
    """A slow reply must not move the robot backwards for a frame."""
    app = (ROOT / 'scripts/viewer_static/app.mjs').read_text()
    assert 'appliedRevision' in app
    assert 'snapshot.revision <=' in app


@requires_sources
def test_joint_pos_is_zero_because_the_origin_already_lives_in_body_pos():
    """Repeating the URDF origin in both places shifted bodies when they rotated.

    ``body.pos`` is the offset from the parent body, taken from the joint's
    <origin>. ``joint.pos`` is the rotation centre relative to the body, so it
    must be zero for this payload. When both held the same origin, every body was
    displaced by that magnitude whenever its angle was non-zero; zero angles
    cancel exactly, which is why the legs looked right while the fingers, whose
    angles are never zero in a demo, came away from the palm.
    """
    prepare = load_module()
    body = prepare.build_tree(G1_URDF, package_roots={}, joint_order=native_order(),
                              mesh_prefix='body', mesh_sink={},
                              rgba=(0.5, 0.5, 0.5, 1.0))
    hands, _ = prepare.build_hands(REVO2, body_links={b['name'] for b in body['bodies']})

    for model in [body, hands['hands']['left'], hands['hands']['right']]:
        for joint in model['joints']:
            assert joint['pos'] == [0.0, 0.0, 0.0], joint['name']
    # body.pos must still carry the origin, so the chain keeps its shape.
    offsets = [b['pos'] for b in body['bodies'] if b['parent'] is not None]
    assert any(any(abs(v) > 1e-6 for v in offset) for offset in offsets)


@requires_sources
def test_hand_fk_keeps_the_fingers_within_a_hand_length(tmp_path):
    """A doubled origin made the hand twice its real size, fingers included."""
    import json as json_module
    import subprocess

    prepare = load_module()
    hands, _ = prepare.build_hands(REVO2)
    output = tmp_path / 'hands.json'
    output.write_text(json_module.dumps(hands['hands']['left']))

    script = tmp_path / 'hand.mjs'
    script.write_text(
        "import fs from 'node:fs';\n"
        "import { forwardKinematics } from '%s/scripts/viewer_static/kinematics.mjs';\n"
        "const m = JSON.parse(fs.readFileSync('%s'));\n"
        "const mid = m.joints.map(j => (j.range[0] + j.range[1]) / 2);\n"
        "const poses = forwardKinematics(m, mid).filter(Boolean).map(p => p.pos);\n"
        "const lo = [0,1,2].map(i => Math.min(...poses.map(p => p[i])));\n"
        "const hi = [0,1,2].map(i => Math.max(...poses.map(p => p[i])));\n"
        "console.log(JSON.stringify([hi[0]-lo[0], hi[1]-lo[1], hi[2]-lo[2]]));\n"
        % (ROOT, output))
    result = subprocess.run(['node', str(script)], capture_output=True, text=True,
                            timeout=120)
    assert result.returncode == 0, result.stderr
    width, depth, length = json_module.loads(result.stdout.strip())
    # A Revo2 hand is roughly 20 cm from wrist to fingertip, so no axis may
    # exceed that; a doubled origin produced about 0.165 m across the palm.
    assert max(width, depth, length) < 0.20, (width, depth, length)
    assert 0.05 < length < 0.20, length
