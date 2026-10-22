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
