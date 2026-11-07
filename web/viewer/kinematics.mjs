// Pure transform math shared by the 3D scene and the unit tests.
// Hamilton quaternions are wxyz everywhere, matching the generated JSON.

export const isFiniteNumber = value =>
  typeof value === 'number' && Number.isFinite(value);

export function quatMultiply(a, b) {
  const [aw, ax, ay, az] = a;
  const [bw, bx, by, bz] = b;
  return [
    aw * bw - ax * bx - ay * by - az * bz,
    aw * bx + ax * bw + ay * bz - az * by,
    aw * by - ax * bz + ay * bw + az * bx,
    aw * bz + ax * by - ay * bx + az * bw,
  ];
}

export function quatNormalize(q) {
  const length = Math.hypot(q[0], q[1], q[2], q[3]) || 1;
  return [q[0] / length, q[1] / length, q[2] / length, q[3] / length];
}

export function quatRotate(q, v) {
  const [w, x, y, z] = q;
  const [vx, vy, vz] = v;
  const tx = 2 * (y * vz - z * vy);
  const ty = 2 * (z * vx - x * vz);
  const tz = 2 * (x * vy - y * vx);
  return [
    vx + w * tx + y * tz - z * ty,
    vy + w * ty + z * tx - x * tz,
    vz + w * tz + x * ty - y * tx,
  ];
}

export const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
export const subtract = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];

export function axisAngleQuaternion(axis, angle) {
  const half = angle / 2;
  const sine = Math.sin(half);
  return quatNormalize([
    Math.cos(half),
    axis[0] * sine,
    axis[1] * sine,
    axis[2] * sine,
  ]);
}

// One movable joint contributes both the child-body offset and a rotation about
// its own axis, whose centre sits at the joint origin. A body whose joint value
// is missing is reported as null so the caller can hide it rather than guess.
export function forwardKinematics(model, jointValues) {
  const poses = new Array(model.bodies.length).fill(null);
  for (let index = 0; index < model.bodies.length; index += 1) {
    const body = model.bodies[index];
    const parentPose = body.parent === null
      ? { pos: [0, 0, 0], quat: [1, 0, 0, 0] }
      : poses[body.parent];
    if (parentPose === null) {
      poses[index] = null;
      continue;
    }
    let position = add(parentPose.pos, quatRotate(parentPose.quat, body.pos));
    let quaternion = quatNormalize(quatMultiply(parentPose.quat, body.quat_wxyz));
    let valid = true;
    for (const jointIndex of body.joints) {
      const joint = model.joints[jointIndex];
      const angle = jointValues ? jointValues[jointIndex] : null;
      if (!isFiniteNumber(angle)) {
        valid = false;
        break;
      }
      const anchor = add(position, quatRotate(quaternion, joint.pos));
      quaternion = quatNormalize(
        quatMultiply(quaternion, axisAngleQuaternion(joint.axis, angle)));
      position = subtract(anchor, quatRotate(quaternion, joint.pos));
    }
    poses[index] = valid ? { pos: position, quat: quaternion } : null;
  }
  return poses;
}

// A channel value in [0,1] maps proportionally onto each joint's own limit. This
// is the six-channel impression of the hand described in hands.json, not a
// measured angle and not a calibrated mechanical coupling inverse.
export function jointValuesFromChannels(hand, channelValues, channelOrder, options = {}) {
  const invert = options.invertDirection === true;
  const values = new Array(hand.joints.length).fill(null);
  const indexByName = new Map(hand.joints.map((joint, index) => [joint.name, index]));
  channelOrder.forEach((channel, slot) => {
    const value = channelValues ? channelValues[slot] : null;
    const driven = hand.joint_channels[channel] || [];
    for (const name of driven) {
      const index = indexByName.get(name);
      if (index === undefined) continue;
      if (!isFiniteNumber(value)) {
        values[index] = null;
        continue;
      }
      const [lower, upper] = hand.joints[index].range;
      const clamped = Math.min(1, Math.max(0, value));
      values[index] = invert
        ? upper - clamped * (upper - lower)
        : lower + clamped * (upper - lower);
    }
  });
  return values;
}
