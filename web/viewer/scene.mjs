// Three.js scene assembly, modelled directly on the reference viewer in
// LocoManip-WAM (openwam/deploy/viewer/static/scene.mjs).
//
// Three conventions are inherited on purpose, because inventing alternatives is
// what made an earlier version render an empty canvas:
//
// 1. The world stays Z-up, exactly like the URDF. Nothing rotates the robot into
//    a Y-up world; instead the camera declares `up = +Z` and the floor grid is
//    rotated into the XY plane. One less transform means one less way to be wrong.
// 2. Every body node is a direct child of one group, because forwardKinematics
//    already returns root-frame (absolute) poses.
// 3. Geometry is fetched as bytes and parsed by STLLoader.parse, never through
//    STLLoader.load. A gzip payload is decompressed explicitly when the response
//    still carries the gzip magic, so the loader only ever sees raw STL.
import { THREE, OrbitControls, STLLoader } from '/assets/vendor/three.bundle.js';
import { forwardKinematics } from './kinematics.mjs';

const MAX_PARALLEL_ASSET_REQUESTS = 4;

async function fetchMeshBytes(url) {
  const response = await fetch(url, { cache: 'no-store' });
  if (!response.ok) throw new Error(url + ' -> HTTP ' + response.status);
  let data = await response.arrayBuffer();
  const head = new Uint8Array(data, 0, Math.min(2, data.byteLength));
  if (head[0] === 0x1f && head[1] === 0x8b) {
    if (typeof DecompressionStream === 'undefined') {
      throw new Error('this browser cannot decompress gzip meshes locally');
    }
    data = await new Response(
      new Blob([data]).stream().pipeThrough(new DecompressionStream('gzip')),
    ).arrayBuffer();
  }
  return data;
}

// Shared geometry per mesh name. A bounded worker pool keeps the robot host from
// opening dozens of requests and doubling peak memory at once.
export async function readGeometries(meshes, onProgress) {
  const loader = new STLLoader();
  const entries = Object.entries(meshes);
  const geometries = new Map();
  const failures = [];
  let next = 0;
  let done = 0;

  const worker = async () => {
    while (next < entries.length) {
      const [name, record] = entries[next];
      next += 1;
      try {
        const data = await fetchMeshBytes('/assets/' + record.url);
        const geometry = loader.parse(data);
        // STL carries one facet normal per triangle, and some exporters leave it
        // as a zero or inward vector. Without a usable vertex normal a lit
        // material evaluates to black, which on a dark background is
        // indistinguishable from a missing mesh. Recomputing from the triangle
        // winding gives geometry that is guaranteed to catch light.
        geometry.computeVertexNormals();
        // A zero or negative scale would collapse every vertex onto the origin:
        // the vertex count stays correct, the mesh becomes invisible, and only a
        // bounding box drawn from a different source still looks right. Treat any
        // non-positive component as "no scaling" instead of trusting the payload.
        const scale = record.scale;
        const scaleIsUsable = Array.isArray(scale) && scale.length === 3
          && scale.every(value => Number.isFinite(value) && value > 0);
        if (scaleIsUsable && scale.some(value => value !== 1)) {
          geometry.scale(scale[0], scale[1], scale[2]);
        }
        geometry.computeBoundingSphere();
        geometries.set(name, geometry);
      } catch (error) {
        failures.push(name + ': ' + error.message);
      }
      done += 1;
      if (onProgress) onProgress(done, entries.length);
    }
  };

  await Promise.all(Array.from(
    { length: Math.min(MAX_PARALLEL_ASSET_REQUESTS, entries.length) }, worker));
  if (failures.length) throw new Error('mesh load failed: ' + failures.slice(0, 3).join('; '));
  return geometries;
}

export function materialFor(rgba, options = {}) {
  const opacity = options.opacity ?? 1;
  // A diffuse-only material, not a physically based one. Line helpers rendered
  // fine while every Mesh stayed invisible, which is the signature of a PBR
  // shader that failed to compile on the current renderer. Lambert needs no
  // environment map, no metalness lookup and no tone mapping, so it draws on
  // software rasterisers as well as on a discrete GPU.
  return new THREE.MeshLambertMaterial({
    color: new THREE.Color(rgba[0], rgba[1], rgba[2]),
    opacity,
    transparent: opacity < 1,
    depthWrite: opacity > 0.35,
    // The generated STL come from CAD, so winding is not guaranteed. Rendering
    // both faces cannot hide a solid, whereas back-face culling can.
    side: THREE.DoubleSide,
    wireframe: options.wireframe === true,
    // A small emissive floor keeps a mesh visible even if the light rig is wrong.
    emissive: new THREE.Color(rgba[0], rgba[1], rgba[2]).multiplyScalar(0.18),
  });
}

// Build one renderable model. Body nodes are flat children of one group; visual
// meshes hang off their body node so posing a body moves its meshes with it.
export async function buildModel(model, options = {}) {
  const nodes = [];
  const group = new THREE.Group();
  const overrideColor = options.color ?? null;

  // A second instance of the same robot (the model-target overlay) can reuse the
  // parsed geometries: re-downloading and re-parsing 30 MB of STL for a
  // translucent copy would double both the transfer and the memory.
  const geometries = options.geometries
    ?? await readGeometries(model.meshes, options.onProgress);

  for (const body of model.bodies) {
    const node = new THREE.Group();
    group.add(node);
    node.position.set(body.pos[0], body.pos[1], body.pos[2]);
    node.quaternion.set(body.quat_wxyz[1], body.quat_wxyz[2],
                        body.quat_wxyz[3], body.quat_wxyz[0]);
    for (const visual of body.visuals) {
      const geometry = geometries.get(visual.mesh);
      if (!geometry) continue;
      const rgba = overrideColor ?? visual.rgba ?? [0.72, 0.74, 0.78, 1];
      const mesh = new THREE.Mesh(geometry, materialFor(rgba, {
        opacity: options.opacity ?? 1,
        wireframe: options.wireframe,
      }));
      // Keep the geometry out of frustum culling. A single pose sample moves
      // every body to its solved position, and a stale bounding sphere is then
      // enough to cull a mesh that is actually on screen. The scene only has a
      // few dozen meshes, so culling buys nothing and can only mis-fire.
      mesh.frustumCulled = false;
      mesh.position.set(visual.pos[0], visual.pos[1], visual.pos[2]);
      mesh.quaternion.set(visual.quat_wxyz[1], visual.quat_wxyz[2],
                          visual.quat_wxyz[3], visual.quat_wxyz[0]);
      node.add(mesh);
    }
    nodes.push(node);
  }

  // The solved pose is authoritative. A body whose joint value is missing is
  // hidden together with its meshes rather than drawn at a guessed angle.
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
      nodes[index].quaternion.set(pose.quat[1], pose.quat[2], pose.quat[3], pose.quat[0]);
    }
    return poses;
  };

  apply(new Array(model.joints.length).fill(0));

  group.updateWorldMatrix(true, true);
  const bounds = new THREE.Box3().setFromObject(group);
  const size = new THREE.Vector3();
  bounds.getSize(size);
  const meshCount = nodes.reduce((total, node) => total + node.children.length, 0);

  return { group, nodes, apply, model, bounds, size, meshCount,
           geometries, geometryCount: geometries.size };
}

// Camera placement is the reference viewer's known-good home view, in the
// Z-up frame the URDF already uses. No bounds arithmetic is needed to see the
// robot, which keeps a single wrong number from blanking the whole scene.
export const HOME_CAMERA = [3.2, -3.2, 1.45];
export const HOME_TARGET = [0, 0, -0.12];

export function createViewport(container) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0d1522);

  const camera = new THREE.PerspectiveCamera(39, 1, 0.02, 100);
  camera.up.set(0, 0, 1);
  camera.position.set(...HOME_CAMERA);

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  container.appendChild(renderer.domElement);

  scene.add(new THREE.HemisphereLight(0xd4e8ff, 0x33404e, 2.8));
  const key = new THREE.DirectionalLight(0xffffff, 3.5);
  key.position.set(3, -4, 5);
  scene.add(key);
  const fill = new THREE.DirectionalLight(0xc2d4ff, 1.5);
  fill.position.set(-2, 3, 2);
  scene.add(fill);

  // In a Z-up world the ground plane is XY, so the grid is rotated to match.
  const grid = new THREE.GridHelper(4, 20, 0x34465f, 0x1e2b3e);
  grid.rotation.x = Math.PI / 2;
  grid.position.z = -0.02;
  scene.add(grid);
  // No AxesHelper at the origin: the world origin is the pelvis, so its red and
  // green arms poke out of the robot's hip and read as a rendering artefact.

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(...HOME_TARGET);
  controls.enableDamping = false;
  controls.minDistance = 0.15;
  controls.maxDistance = 12;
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

  const api = {
    scene,
    camera,
    controls,
    renderer,
    home: () => {
      camera.position.set(...HOME_CAMERA);
      controls.target.set(...HOME_TARGET);
      controls.update();
    },
    // Measure the model's real bounds. This only reports numbers now: the red
    // outline it used to draw was a debugging aid and is not wanted in normal
    // use, while the numbers still feed the on-page diagnostic line.
    bounds: object => {
      object.updateWorldMatrix(true, true);
      const box = new THREE.Box3().setFromObject(object);
      if (box.isEmpty()) return null;
      const center = new THREE.Vector3();
      const size = new THREE.Vector3();
      box.getCenter(center);
      box.getSize(size);
      return { center, size, box };
    },
    add: object => scene.add(object),
    remove: object => scene.remove(object),
    dispose: () => {
      running = false;
      observer.disconnect();
      renderer.dispose();
    },
    resetView: () => api.home(),
  };
  return api;
}
