// Three.js scene assembly for one URDF-derived model. Meshes are served as
// gzip-compressed STL with Content-Encoding set, so the loader receives the raw
// STL bytes without a second decompression step here.
import { THREE, OrbitControls, STLLoader } from '/assets/vendor/three.bundle.js';
import { forwardKinematics } from './kinematics.mjs';

const loader = new STLLoader();

function loadGeometry(url) {
  return new Promise((resolve, reject) => {
    loader.load(url, resolve, undefined, reject);
  });
}

function materialFor(rgba, options) {
  return new THREE.MeshStandardMaterial({
    color: new THREE.Color(rgba[0], rgba[1], rgba[2]),
    opacity: options.opacity ?? 1,
    transparent: (options.opacity ?? 1) < 1,
    metalness: 0.12,
    roughness: 0.72,
    depthWrite: (options.opacity ?? 1) > 0.35,
    side: THREE.DoubleSide,
    wireframe: options.wireframe === true,
  });
}

// Build one renderable model. Visual meshes hang off their body node, so posing
// a body moves every mesh attached to it without extra bookkeeping.
export async function buildModel(model, options = {}) {
  const opacity = options.opacity ?? 1;
  const overrideColor = options.color ?? null;
  const nodes = [];
  const group = new THREE.Group();
  const wrapper = new THREE.Group();
  wrapper.add(group);

  const geometries = new Map();
  const meshEntries = [...new Set(
    model.bodies.flatMap(body => body.visuals.map(visual => visual.mesh)))];

  await Promise.all(meshEntries.map(async name => {
    const record = model.meshes[name];
    if (!record) return;
    try {
      const geometry = await loadGeometry('/assets/' + record.url);
      if (Array.isArray(record.scale)
          && record.scale.some(value => value !== 1)) {
        geometry.scale(record.scale[0], record.scale[1], record.scale[2]);
      }
      geometries.set(name, geometry);
    } catch (error) {
      console.warn('viewer: mesh failed to load', name, error);
    }
  }));

  for (const body of model.bodies) {
    const node = new THREE.Group();
    const parentNode = body.parent === null ? group : nodes[body.parent];
    (parentNode ?? group).add(node);
    node.position.set(body.pos[0], body.pos[1], body.pos[2]);
    node.quaternion.set(
      body.quat_wxyz[1], body.quat_wxyz[2], body.quat_wxyz[3], body.quat_wxyz[0]);
    for (const visual of body.visuals) {
      const geometry = geometries.get(visual.mesh);
      if (!geometry) continue;
      const rgba = overrideColor ?? visual.rgba ?? [0.72, 0.74, 0.78, 1];
      const mesh = new THREE.Mesh(geometry, materialFor(rgba, {
        opacity, wireframe: options.wireframe,
      }));
      mesh.position.set(visual.pos[0], visual.pos[1], visual.pos[2]);
      mesh.quaternion.set(
        visual.quat_wxyz[1], visual.quat_wxyz[2], visual.quat_wxyz[3],
        visual.quat_wxyz[0]);
      node.add(mesh);
    }
    nodes.push(node);
  }

  // The solved pose is authoritative each frame; a body whose joint value is
  // missing is hidden with its children rather than drawn at a guessed angle.
  const apply = jointValues => {
    const poses = forwardKinematics(model, jointValues);
    for (let index = 0; index < nodes.length; index += 1) {
      const pose = poses[index];
      if (pose === null) {
        nodes[index].visible = false;
        continue;
      }
      nodes[index].visible = true;
      nodes[index].position.set(pose.pos[0], pose.pos[1], pose.pos[2]);
      nodes[index].quaternion.set(
        pose.quat[1], pose.quat[2], pose.quat[3], pose.quat[0]);
    }
    return poses;
  };

  return { group: wrapper, nodes, apply, model };
}

export function createViewport(container) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x14161a);
  const camera = new THREE.PerspectiveCamera(42, 1, 0.05, 60);
  camera.position.set(2.4, 1.6, 2.6);
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  container.appendChild(renderer.domElement);

  scene.add(new THREE.HemisphereLight(0xdfe6f2, 0x30343c, 1.1));
  const key = new THREE.DirectionalLight(0xffffff, 1.5);
  key.position.set(3, 6, 4);
  scene.add(key);
  const fill = new THREE.DirectionalLight(0x9fb4d0, 0.6);
  fill.position.set(-4, 2, -3);
  scene.add(fill);

  const grid = new THREE.GridHelper(6, 24, 0x2a303a, 0x21262e);
  grid.position.y = -0.02;
  scene.add(grid);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0, 0.75, 0);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.update();

  const resize = () => {
    const width = container.clientWidth || 640;
    const height = container.clientHeight || 420;
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(container);
  resize();

  let running = true;
  const tick = () => {
    if (!running) return;
    controls.update();
    renderer.render(scene, camera);
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);

  return {
    scene,
    camera,
    controls,
    add: object => scene.add(object),
    remove: object => scene.remove(object),
    dispose: () => {
      running = false;
      observer.disconnect();
      renderer.dispose();
    },
    resetView: () => {
      camera.position.set(2.4, 1.6, 2.6);
      controls.target.set(0, 0.75, 0);
      controls.update();
    },
  };
}
