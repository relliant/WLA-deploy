#!/usr/bin/env python3
"""Convert robot URDF sources into the read-only Web viewer payloads.

The viewer renders a 29-DOF G1 body plus two BrainCo Revo2 hands. It needs a
static transform tree, per-joint limits and losslessly compressed meshes; it
never needs a physics engine, a ROS installation or a GPU.

Inputs are explicit URDF trees, outputs are three JSON files plus gzipped STL:

    assets/viewer/robot.json           body transform tree (29 revolute joints)
    assets/viewer/hands.json           both hands plus the six-channel mapping
    assets/viewer/asset-manifest.json  provenance, hashes, compression sizes
    assets/viewer/meshes/{body,hand_left,hand_right}/*.STL.gz

Two identities are asserted rather than assumed, because a silent mismatch would
make the viewer render a plausible but wrong robot:

* the body joint order must equal ``BodyJointNames()`` in the native observation
  header, which is the order the controller publishes ``body_q`` in;
* every movable hand joint must be driven by exactly one of the six SDK
  channels, so no finger is left static and none is driven twice.

Nothing here opens a device, starts a process or contacts a robot.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ElementTree

ROOT = Path(__file__).resolve().parents[2]

DEFAULT_G1_URDF = Path(
    '/home/sia_luo/Project/WholeBodyControl-PolicyTraining/data_processing/'
    'assets/unitree_g1/g1_custom_collision_29dof.urdf')
DEFAULT_REVO2_DIR = ROOT / 'assets/revo2_description'
DEFAULT_OUTPUT = ROOT / 'assets/viewer'
DEFAULT_JOINT_CONTRACT = ROOT / 'native/md_wla/body_observation.hpp'

# The six SDK channels in wire order. This is the order the model emits and the
# hand agent consumes, so it is the only order the viewer may assume.
HAND_CHANNELS = ('thumb_flex', 'thumb_opposition', 'index', 'middle', 'ring', 'pinky')
FINGERS = ('index', 'middle', 'ring', 'pinky')
EXPECTED_HAND_JOINTS = 11
# Where each hand model hangs in the body tree. The G1 URDF ends each arm with a
# ``*_rubber_hand`` placeholder link whose frame is the real mounting flange: it
# sits 41.5 mm beyond the wrist yaw joint and its mesh extends along +X, i.e.
# along the forearm. Attaching to ``wrist_yaw_link`` instead put the hand inside
# the forearm and kept it pointing along +Z, 90 degrees out of alignment.
HAND_ATTACHMENT = {'left': 'left_rubber_hand', 'right': 'right_rubber_hand'}
# The Revo2 description measures fingers along its own +Z, while the G1 flange
# faces +X. Rotating +90 degrees about Y maps +Z onto +X, so the fingers follow
# the forearm. Both hands use the same rotation because the two Revo2 models are
# mirrored in Y, which keeps the palms facing each other.
HAND_MOUNT_QUAT_WXYZ = [0.7071067811865476, 0.0, 0.7071067811865476, 0.0]
# The URDF's own hand is a solid placeholder, not the Revo2 geometry. Keeping its
# visual would draw two overlapping hands in different poses.
PLACEHOLDER_HAND_SUFFIX = '_rubber_hand'

DEFAULT_VISUAL_RGBA = (0.72, 0.74, 0.78, 1.0)
HAND_VISUAL_RGBA = {'left': (0.86, 0.63, 0.43, 1.0), 'right': (0.43, 0.63, 0.86, 1.0)}


class AssetError(ValueError):
    """A source tree cannot produce a faithful viewer payload."""


def fail(message):
    raise AssetError(message)


def sha256_of(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def numbers(text, count, label, default=0.0):
    """Parse a whitespace separated URDF attribute of an exact arity.

    ``default`` matters per attribute: an omitted ``<origin xyz>`` really is the
    origin, but an omitted ``<mesh scale>`` is 1, not 0. Returning zeros for the
    scale collapsed every vertex of every mesh onto the origin, which rendered as
    an invisible robot with a correct vertex count.
    """
    if text is None:
        return [default] * count
    parts = text.split()
    if len(parts) != count:
        fail(f'{label} must have {count} components, got {text!r}')
    try:
        values = [float(part) for part in parts]
    except ValueError as error:
        raise AssetError(f'{label} is not numeric: {text!r}') from error
    if not all(math.isfinite(value) for value in values):
        fail(f'{label} must be finite: {text!r}')
    return values


def rpy_to_quaternion(roll, pitch, yaw):
    """URDF fixed-axis roll/pitch/yaw to Hamilton wxyz."""
    cosine_roll, sine_roll = math.cos(roll / 2), math.sin(roll / 2)
    cosine_pitch, sine_pitch = math.cos(pitch / 2), math.sin(pitch / 2)
    cosine_yaw, sine_yaw = math.cos(yaw / 2), math.sin(yaw / 2)
    return [
        cosine_roll * cosine_pitch * cosine_yaw + sine_roll * sine_pitch * sine_yaw,
        sine_roll * cosine_pitch * cosine_yaw - cosine_roll * sine_pitch * sine_yaw,
        cosine_roll * sine_pitch * cosine_yaw + sine_roll * cosine_pitch * sine_yaw,
        cosine_roll * cosine_pitch * sine_yaw - sine_roll * sine_pitch * cosine_yaw,
    ]


def origin_of(element, label):
    """Return ``(pos, quat_wxyz)`` from a URDF ``<origin>`` child."""
    origin = element.find('origin') if element is not None else None
    if origin is None:
        return [0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]
    position = numbers(origin.get('xyz'), 3, label + ' xyz')
    roll, pitch, yaw = numbers(origin.get('rpy'), 3, label + ' rpy')
    return position, rpy_to_quaternion(roll, pitch, yaw)


def mesh_basename(filename, label):
    if not filename:
        fail(f'{label} has a mesh geometry without a filename')
    name = filename.rsplit('/', 1)[-1]
    stem = re.sub(r'\.(stl|STL)$', '', name)
    if not stem:
        fail(f'{label} has an unusable mesh filename: {filename!r}')
    return stem


def resolve_mesh(filename, urdf_path, package_roots):
    """Map a URDF mesh URI to a local file, refusing to guess silently."""
    if filename.startswith('package://'):
        remainder = filename[len('package://'):]
        package, _, relative = remainder.partition('/')
        base = package_roots.get(package)
        if base is None:
            fail(f'{urdf_path.name} references package {package!r} which was not provided')
        candidate = Path(base) / relative
    elif filename.startswith('file://'):
        candidate = Path(filename[len('file://'):])
    elif filename.startswith('/'):
        candidate = Path(filename)
    else:
        candidate = urdf_path.parent / filename
    if candidate.is_symlink() or not candidate.is_file():
        fail(f'{urdf_path.name} references a missing mesh: {candidate}')
    return candidate


def read_urdf(path):
    try:
        return ElementTree.parse(path).getroot()
    except ElementTree.ParseError as error:
        raise AssetError(f'{path} is not valid XML: {error}') from error


def is_movable(joint):
    return joint.get('type') in ('revolute', 'continuous', 'prismatic')


def native_joint_order(header_path=DEFAULT_JOINT_CONTRACT):
    """Read ``BodyJointNames()`` so the viewer order equals the published order."""
    text = Path(header_path).read_text()
    if 'BodyJointNames' not in text:
        fail(f'{header_path} does not declare BodyJointNames()')
    block = text.split('BodyJointNames()', 1)[1].split('names{{', 1)[1].split('}}', 1)[0]
    names = re.findall(r'"([^"]+)"', block)
    if len(names) != 29:
        fail(f'{header_path} must list 29 body joints, found {len(names)}')
    return names


def ordered_links(root, urdf_path):
    """Link names with every parent before its children."""
    parent_of, joints_by_child = {}, {}
    for joint in root.findall('joint'):
        parent, child = joint.find('parent'), joint.find('child')
        if parent is None or child is None:
            fail(f'{urdf_path} has an incomplete joint: {joint.get("name")!r}')
        child_link = child.get('link')
        if child_link in parent_of:
            fail(f'{urdf_path} gives link {child_link!r} two parents')
        parent_of[child_link] = parent.get('link')
        joints_by_child[child_link] = joint
    link_names = [link.get('name') for link in root.findall('link')]
    roots = [name for name in link_names if name not in parent_of]
    if len(roots) != 1:
        fail(f'{urdf_path} must have exactly one root link, found {roots}')
    ordered, pending, placed = [], list(link_names), {roots[0]}
    while pending:
        ready = [name for name in pending
                 if name == roots[0] or parent_of.get(name) in placed]
        if not ready:
            fail(f'{urdf_path} has a cycle or orphaned links: {pending[:5]}')
        for name in ready:
            ordered.append(name)
            pending.remove(name)
            placed.add(name)
    return ordered, parent_of, joints_by_child, roots[0]


def build_tree(urdf_path, *, package_roots, joint_order, mesh_prefix, mesh_sink,
               rgba, up_axis='Z', extra=None):
    """Turn one URDF into viewer body/joint/mesh structures.

    ``joint_order`` is authoritative when given: the viewer indexes the runtime
    ``body_q`` array by that order, so the URDF must contain exactly those joints.
    """
    root = read_urdf(urdf_path)
    links = root.findall('link')
    if not links:
        fail(f'{urdf_path} declares no links')
    ordered, parent_of, joints_by_child, root_link = ordered_links(root, urdf_path)
    index_of = {name: i for i, name in enumerate(ordered)}

    movable_by_child = {child: joint for child, joint in joints_by_child.items()
                        if is_movable(joint)}
    if joint_order is None:
        joint_order = [movable_by_child[c].get('name') for c in ordered
                       if c in movable_by_child]
    urdf_movable = {joint.get('name') for joint in movable_by_child.values()}
    unknown = sorted(set(joint_order) - urdf_movable)
    missing = sorted(urdf_movable - set(joint_order))
    if unknown or missing:
        fail(f'{urdf_path.name} joints differ from the contract: '
             f'not in URDF={unknown}, not in contract={missing}')
    joint_index = {name: i for i, name in enumerate(joint_order)}

    meshes = {}
    bodies = []
    joints = [None] * len(joint_order)
    for name in ordered:
        link = next(link for link in links if link.get('name') == name)
        visuals = []
        for position, visual in enumerate(link.findall('visual')):
            label = f'{name} visual {position}'
            if name.endswith(PLACEHOLDER_HAND_SUFFIX):
                # Keep the link so the Revo2 hand has a flange to hang from, but
                # skip its own blocky hand entirely: neither its visual nor its
                # mesh record is wanted, otherwise the payload would reference a
                # file that is never written.
                break
            mesh_element = visual.find('geometry/mesh')
            if mesh_element is None:
                continue  # primitive geometry has no STL to serve
            source = resolve_mesh(mesh_element.get('filename'), urdf_path, package_roots)
            stem = mesh_basename(mesh_element.get('filename'), label)
            mesh_name = f'{mesh_prefix}/{stem}' if mesh_prefix else stem
            if mesh_name in meshes and meshes[mesh_name]['source_file'] != source.name:
                fail(f'mesh name collision: {mesh_name}')
            position_vector, quat = origin_of(visual, label)
            scale = numbers(mesh_element.get('scale'), 3, label + ' scale',
                            default=1.0)
            meshes[mesh_name] = {
                'url': f'meshes/{mesh_name}.STL.gz',
                'source_file': str(source),
                'compression': 'gzip',
                'scale': scale,
            }
            mesh_sink[mesh_name] = source
            visuals.append({
                'mesh': mesh_name,
                'pos': position_vector,
                'quat_wxyz': quat,
                'rgba': list(rgba),
            })
        body_joints = []
        child_joint = joints_by_child.get(name)
        if child_joint is not None and is_movable(child_joint):
            order = joint_index[child_joint.get('name')]
            body_joints.append(order)
            # The joint origin is not read here: it is already this body's
            # ``pos``, computed from the same <origin> a few lines below.
            axis_element = child_joint.find('axis')
            axis = numbers(axis_element.get('xyz') if axis_element is not None else None,
                           3, child_joint.get('name') + ' axis')
            limit = child_joint.find('limit')
            if limit is None:
                fail(f'{child_joint.get("name")} is movable but has no <limit>')
            joints[order] = {
                'name': child_joint.get('name'),
                'index': order,
                'body': index_of[name],
                'axis': axis,
                # The URDF origin already lives in this body's ``pos``, which is
                # the offset from the parent body. ``joint.pos`` is the rotation
                # centre *relative to the body*, so it must stay zero: repeating
                # the same origin here shifted a body by the origin magnitude on
                # every non-zero angle. Zero angles cancel the error exactly,
                # which is why the legs looked correct while the fingers, whose
                # angles are never zero in a demo, flew off the palm.
                'pos': [0.0, 0.0, 0.0],
                'range': [float(limit.get('lower', 0.0)), float(limit.get('upper', 0.0))],
            }
        parent = parent_of.get(name)
        if parent is None:
            body_position, body_quat = [0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]
        else:
            body_position, body_quat = origin_of(joints_by_child[name], name)
        bodies.append({
            'name': name,
            'parent': None if parent is None else index_of[parent],
            'pos': body_position,
            'quat_wxyz': body_quat,
            'joints': body_joints,
            'visuals': visuals,
        })
    if any(joint is None for joint in joints):
        fail(f'{urdf_path.name} did not resolve every contracted joint')

    payload = {
        'version': 1,
        'name': Path(urdf_path).stem,
        'source_model': str(urdf_path),
        'source_sha256': sha256_of(urdf_path),
        'units': 'metres, radians',
        'up_axis': up_axis,
        'quaternion_order': 'wxyz',
        'root_mode': 'root_fixed_identity',
        'root_note': 'The root link transform is retained below but not applied: the '
                     'viewer renders the robot relative to its own root, not a world pose.',
        'root_link': root_link,
        'joint_names': list(joint_order),
        'joints': joints,
        'bodies': bodies,
        'meshes': meshes,
    }
    if extra:
        payload.update(extra)
    return payload


def hand_joint_channels(joint_names, side):
    """Group one hand's movable joints into the six SDK channels, or fail."""
    grouped = {channel: [] for channel in HAND_CHANNELS}
    prefix = side + '_'
    for name in joint_names:
        stripped = name[len(prefix):] if name.startswith(prefix) else name
        if not stripped.endswith('_joint'):
            fail(f'{name} does not follow the <side>_<part>_joint pattern')
        part = stripped[: -len('_joint')]
        if part.startswith('thumb_metacarpal'):
            grouped['thumb_opposition'].append(name)
            continue
        if part.startswith('thumb_'):
            grouped['thumb_flex'].append(name)
            continue
        matched = next((finger for finger in FINGERS if part.startswith(finger + '_')), None)
        if matched is None:
            fail(f'{name} does not map to any of the six channels')
        grouped[matched].append(name)
    ordered = {channel: sorted(grouped[channel]) for channel in HAND_CHANNELS}
    assigned = [name for channel in HAND_CHANNELS for name in ordered[channel]]
    if len(assigned) != len(set(assigned)):
        fail(f'{side} hand drives a joint from two channels: {assigned}')
    if sorted(assigned) != sorted(joint_names):
        fail(f'{side} hand leaves joints unmapped: '
             f'{sorted(set(joint_names) - set(assigned))}')
    return ordered


def build_hands(revo2_dir, *, body_links=None):
    """Build the two-hand payload with the six-channel mapping, or fail."""
    revo2_dir = Path(revo2_dir)
    hands, all_meshes, sources = {}, {}, {}
    package_roots = {'revo2_description': revo2_dir}
    joint_channels = {}
    for side in ('left', 'right'):
        urdf_path = revo2_dir / 'urdf' / f'revo2_{side}_hand.urdf'
        if not urdf_path.is_file():
            fail(f'missing hand URDF: {urdf_path}')
        mesh_sink = {}
        payload = build_tree(urdf_path, package_roots=package_roots, joint_order=None,
                             mesh_prefix=f'hand_{side}', mesh_sink=mesh_sink,
                             rgba=HAND_VISUAL_RGBA[side])
        if len(payload['joints']) != EXPECTED_HAND_JOINTS:
            fail(f'{side} hand must have {EXPECTED_HAND_JOINTS} movable joints, '
                 f'found {len(payload["joints"])}')
        channels = hand_joint_channels(payload['joint_names'], side)
        joint_channels[side] = channels
        attachment = HAND_ATTACHMENT[side]
        if body_links is not None and attachment not in body_links:
            fail(f'body tree has no attachment link {attachment!r} for the {side} hand')
        hands[side] = {
            'attachment': attachment,
            'mount': {
                'pos': [0.0, 0.0, 0.0],
                'quat_wxyz': list(HAND_MOUNT_QUAT_WXYZ),
                'note': (
                    'The Revo2 description measures its fingers along +Z, while this '
                    'flange faces +X along the forearm, so the mount rotates +Z onto '
                    '+X. This affects only the preview; no commanded value changes.'),
            },
            'attachment_note': (
                'The URDF ends each arm with a *_rubber_hand placeholder; that link '
                'is the real mounting flange, and its own visual is hidden so the '
                'Revo2 geometry is the only hand drawn.'),
            'joint_names': payload['joint_names'],
            'joints': payload['joints'],
            'bodies': payload['bodies'],
            'meshes': payload['meshes'],
            'joint_channels': {
                channel: channels[channel] for channel in HAND_CHANNELS
            },
        }
        all_meshes.update(payload['meshes'])
        sources.update(mesh_sink)

    payload = {
        'version': 1,
        'source_model': str(revo2_dir / 'urdf/revo2_left_hand.urdf'),
        'source_sha256': sha256_of(revo2_dir / 'urdf/revo2_left_hand.urdf'),
        'units': 'metres, radians',
        'up_axis': 'Z',
        'quaternion_order': 'wxyz',
        'mapping': 'revo2-six-channel-proportional-v1',
        'channels': list(HAND_CHANNELS),
        # Both defaults below are viewer conventions, not hardware facts. The page
        # exposes a direction toggle so an operator can correct them in place.
        'direction': {
            'zero_means': 'open',
            'one_means': 'closed',
            'source': 'URDF limits run 0 -> positive and raw_to_normalized is '
                      'monotonic, so a larger normalised value is a larger joint angle',
            'verified_on_hardware': False,
        },
        'coupling': {
            'mode': 'per_joint_proportional_to_limit',
            'note': 'Each joint driven by a channel follows the same normalised value '
                    'scaled by its own URDF limit. This is a six-channel impression of '
                    'the hand, not measured joint angles and not a calibrated '
                    'mechanical coupling inverse.',
        },
        'mapping_note': (
            'thumb_flex drives the thumb proximal and distal joints; '
            'thumb_opposition drives the thumb metacarpal, the joint rotating about '
            'the palm normal; each of index/middle/ring/pinky drives that finger\'s '
            'proximal and distal joints.'),
        'joint_channels': joint_channels,
        'hands': hands,
        'meshes': all_meshes,
    }
    return payload, sources


def write_meshes(sources, output_dir):
    """Gzip every STL losslessly and report the per-file sizes."""
    records = {}
    total_raw = total_packed = 0
    for mesh_name, source in sorted(sources.items()):
        relative = Path('meshes') / (mesh_name + '.STL.gz')
        target = Path(output_dir) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = source.read_bytes()
        packed = gzip.compress(raw, compresslevel=9, mtime=0)
        target.write_bytes(packed)
        if gzip.decompress(packed) != raw:
            fail(f'gzip round trip changed {source}')
        total_raw += len(raw)
        total_packed += len(packed)
        records[str(relative).replace('\\', '/')] = {
            'source_file': str(source),
            'source_sha256': hashlib.sha256(raw).hexdigest(),
            'raw_bytes': len(raw),
            'packed_bytes': len(packed),
        }
    return records, total_raw, total_packed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--g1-urdf', type=Path, default=DEFAULT_G1_URDF,
                        help='body URDF providing the 29 revolute joints')
    parser.add_argument('--revo2-dir', type=Path, default=DEFAULT_REVO2_DIR,
                        help='Revo2 description package root (holds urdf/ and meshes/)')
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT,
                        help='viewer asset root; meshes/ and the JSON files are written here')
    parser.add_argument('--joint-contract', type=Path, default=DEFAULT_JOINT_CONTRACT,
                        help='native observation header that defines the body joint order')
    args = parser.parse_args(argv)

    output = args.output.resolve()
    if output.exists() and not output.is_dir():
        parser.error(f'--output is not a directory: {output}')
    joint_order = native_joint_order(args.joint_contract)

    body_sources = {}
    body = build_tree(args.g1_urdf.resolve(), package_roots={}, joint_order=joint_order,
                      mesh_prefix='body', mesh_sink=body_sources, rgba=DEFAULT_VISUAL_RGBA)
    if len(body['joints']) != len(joint_order):
        fail('body joint count changed while building')

    body_links = {body['name'] for body in body['bodies']}
    hands, hand_sources = build_hands(args.revo2_dir, body_links=body_links)
    sources = {}
    for name, source in {**body_sources, **hand_sources}.items():
        if name in sources and sources[name] != source:
            fail(f'mesh name collision between body and hands: {name}')
        sources[name] = source

    output.mkdir(parents=True, exist_ok=True)
    (output / 'robot.json').write_text(json.dumps(body, indent=1) + '\n')
    (output / 'hands.json').write_text(json.dumps(hands, indent=1) + '\n')
    mesh_records, total_raw, total_packed = write_meshes(sources, output)

    manifest = {
        'schema': 'md_wla.viewer_assets.v1',
        'sources': {
            'body_urdf': str(args.g1_urdf.resolve()),
            'body_urdf_sha256': sha256_of(args.g1_urdf),
            'hand_urdf_left': str((args.revo2_dir / 'urdf/revo2_left_hand.urdf').resolve()),
            'hand_urdf_left_sha256': sha256_of(args.revo2_dir / 'urdf/revo2_left_hand.urdf'),
            'hand_urdf_right': str((args.revo2_dir / 'urdf/revo2_right_hand.urdf').resolve()),
            'hand_urdf_right_sha256': sha256_of(args.revo2_dir / 'urdf/revo2_right_hand.urdf'),
            'joint_contract': str(args.joint_contract.resolve()),
            'joint_contract_sha256': sha256_of(args.joint_contract),
        },
        'body': {
            'joints': len(body['joints']),
            'bodies': len(body['bodies']),
            'joint_order_source': 'BodyJointNames() in the native observation header',
        },
        'hands': {
            'channels': list(HAND_CHANNELS),
            'joints_per_hand': EXPECTED_HAND_JOINTS,
        },
        'meshes': mesh_records,
        'total_mesh_bytes': total_raw,
        'total_compressed_bytes': total_packed,
        'licenses': {
            'revo2_description': 'Provided by the operator from the BrainCo Revo2 '
                                 'description package; see its LICENSE.',
            'g1_urdf': 'Provided by the operator from the Unitree G1 description '
                       'shipped with WholeBodyControl-PolicyTraining; see its LICENSE.',
        },
        'note': 'Only the visual STL are served. Collision and inertial data stay out '
                'of the viewer payload.',
    }
    (output / 'asset-manifest.json').write_text(json.dumps(manifest, indent=1) + '\n')

    print(json.dumps({
        'output': str(output),
        'body_joints': len(body['joints']),
        'body_bodies': len(body['bodies']),
        'hand_joints_per_side': EXPECTED_HAND_JOINTS,
        'meshes': len(mesh_records),
        'mesh_megabytes': round(total_raw / 1e6, 1),
        'compressed_megabytes': round(total_packed / 1e6, 1),
        'controller_constructed': False,
    }, indent=1))


if __name__ == '__main__':
    raise SystemExit(main())
