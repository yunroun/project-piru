import * as THREE from "three";
import {GLTFLoader} from "three/addons/loaders/GLTFLoader.js";
import {VRMLoaderPlugin, VRMUtils} from "@pixiv/three-vrm";

const send = type => parent.postMessage({type}, "*");
let pose = {x: 0, y: 0, breath: 0, blink: false, energy: 0, state: "idle"};
let loading = false;

window.addEventListener("message", async event => {
  if (event.source !== parent) return;
  if (event.data?.type === "pose") {
    pose = event.data;
  } else if (event.data?.type === "vrm-model" && !loading && event.data.model instanceof ArrayBuffer) {
    loading = true;
    try {
      await render(event.data.model);
      send("vrm-ready");
    } catch {
      send("vrm-failed");
    }
  }
});
send("vrm-handshake");

async function render(model) {
  const manager = new THREE.LoadingManager();
  manager.setURLModifier(url => {
    if (/^(blob:|data:)/.test(url)) return url;
    throw Error("VRM asset must be embedded");
  });
  const loader = new GLTFLoader(manager);
  loader.register(parser => new VRMLoaderPlugin(parser));
  const gltf = await loader.parseAsync(model, "");
  const vrm = gltf.userData.vrm;
  if (!vrm?.humanoid) throw Error("VRM humanoid is missing");
  VRMUtils.rotateVRM0(vrm);
  vrm.scene.updateMatrixWorld(true);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(29, 1, .01, 100);
  const renderer = new THREE.WebGLRenderer({alpha: true, antialias: true});
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  document.body.append(renderer.domElement);
  renderer.domElement.addEventListener("webglcontextlost", () => send("vrm-failed"), {once: true});
  scene.add(vrm.scene, new THREE.HemisphereLight(0xffe8de, 0x536897, 1.8));
  const key = new THREE.DirectionalLight(0xffecdf, 2.1);
  key.position.set(1, 2, 3);
  const rim = new THREE.DirectionalLight(0x79c0ff, 2.6);
  rim.position.set(-2, 1, -3);
  scene.add(key, rim);

  const bone = name => vrm.humanoid.getNormalizedBoneNode(name);
  const head = bone("head");
  const hips = bone("hips");
  const chest = bone("upperChest") || bone("chest") || bone("spine");
  if (!head || !hips) throw Error("VRM rig is incomplete");
  const headPoint = head.getWorldPosition(new THREE.Vector3());
  const hipPoint = hips.getWorldPosition(new THREE.Vector3());
  const size = Math.max(.05, headPoint.distanceTo(hipPoint));
  const center = headPoint.clone().lerp(hipPoint, .32);
  const armLeft = bone("leftUpperArm");
  const armRight = bone("rightUpperArm");
  if (armLeft) armLeft.rotation.z -= 1.14;
  if (armRight) armRight.rotation.z += 1.14;
  const gaze = new THREE.Object3D();
  scene.add(gaze);
  if (vrm.lookAt) vrm.lookAt.target = gaze;

  function resize() {
    const width = Math.max(innerWidth, 1);
    const height = Math.max(innerHeight, 1);
    camera.aspect = width / height;
    const distance = size * (2.8 + Math.max(0, 1 - camera.aspect));
    camera.near = distance / 100;
    camera.far = distance * 50;
    camera.position.set(center.x, center.y, center.z + distance);
    camera.lookAt(center);
    camera.updateProjectionMatrix();
    renderer.setSize(width, height);
  }
  window.addEventListener("resize", resize);
  resize();
  let previous = performance.now();
  function step(now) {
    const dt = Math.min(.05, Math.max(0, (now - previous) / 1000));
    previous = now;
    head.rotation.x = pose.y * .013 + (pose.state === "listening" ? .045 : 0);
    head.rotation.y = pose.x * .022;
    head.rotation.z = pose.breath * .017 + (pose.state === "thinking" ? -.045 : 0);
    if (chest) chest.rotation.x = pose.breath * .024;
    gaze.position.set(headPoint.x + pose.x * size / 13, headPoint.y - pose.y * size / 14, camera.position.z);
    const expressions = vrm.expressionManager;
    expressions?.setValue("blink", pose.blink ? 1 : 0);
    expressions?.setValue("aa", pose.energy * .78);
    expressions?.setValue("oh", pose.energy * .22);
    expressions?.setValue("happy", pose.state === "greeting" || pose.state === "complete" ? .28 : .08);
    expressions?.setValue("relaxed", pose.state === "listening" ? .26 : 0);
    expressions?.setValue("surprised", pose.state === "thinking" ? .14 : 0);
    vrm.update(dt);
    renderer.render(scene, camera);
    requestAnimationFrame(step);
  }
  step(performance.now());
}
