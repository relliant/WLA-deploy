// Hand overlay: three independent streams of the same six-channel vector.
//
// measured  real feedback from the hand agent
// model     the plan row the model emitted
// published what the sender actually put on the wire
//
// Each stream is its own model instance so they can be compared side by side or
// hidden. The pose is a proportional impression of the six channels; it is not
// measured joint angles.

import { buildModel } from './scene.mjs';
import { jointValuesFromChannels } from './kinematics.mjs';

export const HAND_STREAMS = [
  { key: 'measured', label: 'measured', color: [0.36, 0.82, 0.62], opacity: 1.0 },
  { key: 'model', label: 'model target', color: [0.42, 0.62, 0.95], opacity: 0.55 },
  { key: 'published', label: 'published', color: [0.95, 0.72, 0.32], opacity: 0.35 },
];

export class HandOverlay {
  constructor(viewport, handsDefinition, bodyModel, bodyNodes) {
    this.viewport = viewport;
    this.definition = handsDefinition;
    this.bodyModel = bodyModel;
    this.bodyNodes = bodyNodes;
    this.channelOrder = handsDefinition.channels;
    this.streams = new Map();
    this.enabled = { measured: true, model: true, published: false };
    this.visible = true;
  }

  async build() {
    for (const side of ['left', 'right']) {
      const hand = this.definition.hands[side];
      const attachmentIndex = this.bodyModel.bodies.findIndex(
        body => body.name === hand.attachment);
      if (attachmentIndex < 0) {
        console.warn('viewer: hand attachment link missing', hand.attachment);
        continue;
      }
      const parentNode = this.bodyNodes[attachmentIndex];
      for (const stream of HAND_STREAMS) {
        // The world is Z-up like the URDF, so the hand model needs no extra
        // rotation: it inherits the wrist node's frame directly.
        const renderable = await buildModel(
          { bodies: hand.bodies, joints: hand.joints, meshes: hand.meshes },
          { color: stream.color, opacity: stream.opacity });
        // Apply the declared mount transform. The flange faces +X along the
        // forearm while the hand measures its fingers along +Z, so an identity
        // mount would leave every hand inside the forearm and turned 90 degrees.
        const mount = hand.mount ?? {};
        const mountPos = mount.pos ?? [0, 0, 0];
        const mountQuat = mount.quat_wxyz ?? [1, 0, 0, 0];
        renderable.group.position.set(mountPos[0], mountPos[1], mountPos[2]);
        renderable.group.quaternion.set(
          mountQuat[1], mountQuat[2], mountQuat[3], mountQuat[0]);
        // A hand model carries no joint values of its own until a sample arrives,
        // so start fully hidden rather than collapsed at zero.
        renderable.apply(null);
        parentNode.add(renderable.group);
        this.streams.set(`${side}:${stream.key}`, renderable);
      }
    }
    return this;
  }

  setEnabled(key, enabled) {
    this.enabled[key] = enabled;
    for (const [name, renderable] of this.streams) {
      const streamKey = name.split(':')[1];
      renderable.group.visible = this.visible && this.enabled[streamKey];
    }
  }

  setVisible(visible) {
    this.visible = visible;
    for (const [name, renderable] of this.streams) {
      const streamKey = name.split(':')[1];
      renderable.group.visible = visible && this.enabled[streamKey];
    }
  }

  update(snapshot, options = {}) {
    const hands = snapshot?.hands ?? {};
    for (const side of ['left', 'right']) {
      const hand = this.definition.hands[side];
      for (const stream of HAND_STREAMS) {
        const renderable = this.streams.get(`${side}:${stream.key}`);
        if (!renderable) continue;
        const sample = hands[stream.key];
        const channels = sample ? sample[side] : null;
        if (!Array.isArray(channels)) {
          renderable.group.visible = false;
          continue;
        }
        const values = jointValuesFromChannels(
          hand, channels, this.channelOrder, options);
        renderable.apply(values);
        renderable.group.visible = this.visible && this.enabled[stream.key];
      }
    }
  }
}
