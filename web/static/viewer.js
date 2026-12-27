import * as THREE from 'three';
import { OrbitControls } from '/static/vendor/OrbitControls.js';

const RECORD_BYTES = 15;
const RGB_LINEAR = Float32Array.from({length:256}, (_, i) => THREE.ColorManagement.toWorkingColorSpace(
  new THREE.Color(i / 255, i / 255, i / 255), THREE.SRGBColorSpace).r);
const HEAT = ['#31478b', '#398d98', '#a0c98e', '#e3a458', '#b94946'].map(value => new THREE.Color(value));

function cloud(buffer) {
  const size = buffer.byteLength / RECORD_BYTES;
  if (!Number.isInteger(size) || size < 1) throw new Error('Amostra de pontos inválida.');
  const source = new DataView(buffer);
  const xyz = new Float32Array(size * 3);
  const rgb = new Float32Array(size * 3);
  const box = new THREE.Box3();
  const sample = new THREE.Vector3();
  for (let i = 0; i < size; i++) {
    const byte = i * RECORD_BYTES, axis = i * 3;
    sample.set(source.getFloat32(byte, true), -source.getFloat32(byte + 4, true), -source.getFloat32(byte + 8, true));
    box.expandByPoint(sample);
    sample.toArray(xyz, axis);
    for (let c = 0; c < 3; c++) rgb[axis + c] = RGB_LINEAR[source.getUint8(byte + 12 + c)];
  }
  const center = box.getCenter(new THREE.Vector3());
  const span = box.getSize(new THREE.Vector3());
  const scale = 2.5 / Math.max(span.x, span.y, span.z, 0.00001);
  const density = new Float32Array(size);
  const indices = new Uint16Array(size);
  const cells = new Uint32Array(27 ** 3);
  for (let i = 0; i < size; i++) {
    const axis = i * 3;
    const x = Math.min(26, Math.floor(27 * (xyz[axis] - box.min.x) / Math.max(span.x, 0.00001)));
    const y = Math.min(26, Math.floor(27 * (xyz[axis + 1] - box.min.y) / Math.max(span.y, 0.00001)));
    const z = Math.min(26, Math.floor(27 * (xyz[axis + 2] - box.min.z) / Math.max(span.z, 0.00001)));
    const cell = x + 27 * (y + 27 * z);
    indices[i] = cell;
    cells[cell]++;
    xyz[axis] = (xyz[axis] - center.x) * scale;
    xyz[axis + 1] = (xyz[axis + 1] - center.y) * scale;
    xyz[axis + 2] = (xyz[axis + 2] - center.z) * scale;
  }
  let maxDensity = 1;
  for (const n of cells) maxDensity = Math.max(n, maxDensity);
  for (let i = 0; i < size; i++) density[i] = Math.log(cells[indices[i]]) / Math.max(Math.log(maxDensity), 1);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(xyz, 3));
  geometry.setAttribute('color', new THREE.BufferAttribute(rgb.slice(), 3));
  const material = new THREE.PointsMaterial({size:2, sizeAttenuation:false, vertexColors:true});
  return {object:new THREE.Points(geometry, material), size, xyz, rgb, density, height:span.y * scale};
}

export class CloudViewer {
  constructor(host, onChange) {
    this.host = host;
    this.onChange = onChange;
    this.renderer = new THREE.WebGLRenderer({antialias:false, powerPreference:'high-performance'});
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.4));
    this.renderer.setScissorTest(true);
    this.renderer.domElement.tabIndex = 0;
    this.renderer.domElement.setAttribute('aria-label','Vista 3D. Use o mouse ou as setas.');
    host.append(this.renderer.domElement);
    this.camera = new THREE.PerspectiveCamera(38, 1, 0.01, 100);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.minDistance = 0.15;
    this.controls.maxDistance = 24;
    this.controls.minZoom = 0.16;
    this.controls.maxZoom = 10;
    this.controls.autoRotateSpeed = 1.15;
    this.controls.listenToKeyEvents(this.renderer.domElement);
    this.controls.addEventListener('change', () => this.requestRender());
    this.controls.addEventListener('end', () => {
      this.lastDepth = 0;
      this.requestRender();
    });
    this.pane = this.makeScene();
    this.options = {mode:'rgb', size:2, opacity:1, ratio:1, grid:true, axes:true, rotation:false, background:'#0c0f12'};
    this.lastDepth = 0;
    this.frame = null;
    this.reset();
    this.resize = new ResizeObserver(() => this.requestRender());
    this.resize.observe(host);
  }

  makeScene() {
    const scene = new THREE.Scene();
    const grid = new THREE.GridHelper(6, 24, '#384c49', '#243331');
    grid.position.y = -1.31;
    const axes = new THREE.AxesHelper(0.40);
    axes.position.set(-1.47, -1.31, 1.47);
    scene.add(grid, axes);
    return {scene, grid, axes, data:null};
  }

  reset() {
    this.camera.position.set(1.8, 1.24, 4.25);
    this.camera.zoom = 1;
    if (this.camera.isOrthographicCamera) {
      const half = this.camera.position.length() * Math.tan(THREE.MathUtils.degToRad(19));
      this.camera.userData.half = half;
      this.camera.top = half;
      this.camera.bottom = -half;
    }
    this.controls.target.set(0, 0, 0);
    this.controls.update();
    this.requestRender();
  }

  projection(kind) {
    const old = this.camera;
    const target = this.controls.target;
    const distance = old.position.distanceTo(target);
    const halfFov = THREE.MathUtils.degToRad(19);
    if (kind === 'orthographic' && !old.isOrthographicCamera) {
      const half = Math.max(0.02, distance * Math.tan(halfFov));
      this.camera = new THREE.OrthographicCamera(-half, half, half, -half, 0.01, 100);
      this.camera.userData.half = half;
      this.camera.position.copy(old.position);
    } else if (kind === 'perspective' && old.isOrthographicCamera) {
      const newDistance = old.userData.half / old.zoom / Math.tan(halfFov);
      this.camera = new THREE.PerspectiveCamera(38, 1, 0.01, 100);
      this.camera.position.copy(old.position).sub(target).setLength(newDistance).add(target);
    } else {
      return;
    }
    this.controls.object = this.camera;
    this.controls.update();
    this.requestRender();
  }

  set(buffer) {
    const pane = this.pane;
    if (pane.data) {
      pane.scene.remove(pane.data.object);
      pane.data.object.geometry.dispose();
      pane.data.object.material.dispose();
      pane.data = null;
    }
    if (buffer) {
      pane.data = cloud(buffer);
      pane.scene.add(pane.data.object);
    }
    this.configure({mode:this.options.mode});
  }

  graphics() {
    const context = this.renderer.getContext();
    const debug = context.getExtension('WEBGL_debug_renderer_info');
    const renderer = debug && context.getParameter(debug.UNMASKED_RENDERER_WEBGL);
    if (!renderer) return 'WebGL 2 ativo · placa não informada';
    const software = /SwiftShader|llvmpipe|softpipe|Microsoft Basic Render Driver/i.test(renderer);
    return `WebGL 2 · ${software ? 'software · ' : ''}${renderer}`;
  }

  displayed(data) {
    return data ? Math.max(1, Math.floor(data.size * this.options.ratio)) : 0;
  }

  configure(options) {
    Object.assign(this.options, options);
    const config = this.options;
    this.controls.autoRotate = config.rotation;
    const pane = this.pane;
    pane.scene.background = new THREE.Color(config.background);
    pane.grid.visible = config.grid;
    pane.axes.visible = config.axes;
    if (pane.data) {
      const {object} = pane.data;
      object.geometry.setDrawRange(0, this.displayed(pane.data));
      object.material.size = config.size;
      object.material.opacity = config.opacity;
      const transparent = config.opacity < 1;
      if (object.material.transparent !== transparent) {
        object.material.transparent = transparent;
        object.material.depthWrite = !transparent;
        object.material.needsUpdate = true;
      }
      if ('mode' in options) this.paint(pane.data);
    }
    this.onChange(this.displayed(pane.data));
    this.requestRender();
  }

  paint(data) {
    const attribute = data.object.geometry.getAttribute('color');
    const target = attribute.array;
    const mode = this.options.mode;
    if (mode === 'rgb') {
      target.set(data.rgb);
    } else if (mode === 'mono') {
      for (let i = 0; i < target.length; i += 3) {
        const value = data.rgb[i] * 0.21 + data.rgb[i + 1] * 0.72 + data.rgb[i + 2] * 0.07;
        const light = 0.17 + value * 0.83;
        target[i] = light; target[i + 1] = light; target[i + 2] = light;
      }
    } else {
      const direction = this.camera.getWorldDirection(new THREE.Vector3());
      const color = new THREE.Color();
      const span = Math.max(data.height, 0.00001);
      for (let i = 0; i < data.size; i++) {
        const j = i * 3;
        let value;
        if (mode === 'density') value = data.density[i];
        else if (mode === 'height') value = data.xyz[j + 1] / span + 0.5;
        else value = 0.5 + (data.xyz[j] * direction.x + data.xyz[j + 1] * direction.y + data.xyz[j + 2] * direction.z) / 2.5;
        const weight = THREE.MathUtils.clamp(value, 0, 1) * (HEAT.length - 1);
        const band = Math.min(Math.floor(weight), HEAT.length - 2);
        color.copy(HEAT[band]).lerp(HEAT[band + 1], weight - band).toArray(target, j);
      }
    }
    attribute.needsUpdate = true;
  }

  requestRender() {
    if (this.frame === null) this.frame = requestAnimationFrame(now => this.render(now));
  }

  render(now) {
    const width = this.host.clientWidth;
    const height = this.host.clientHeight;
    if (width && height) {
      if (this.width !== width || this.height !== height) {
        this.renderer.setSize(width, height, false);
        this.width = width;
        this.height = height;
      }
      if (this.options.rotation) this.controls.update();
      if (this.options.mode === 'depth' && now - this.lastDepth > 90) {
        if (this.pane.data) this.paint(this.pane.data);
        this.lastDepth = now;
      }
      const aspect = width / height;
      if (this.camera.isOrthographicCamera) {
        this.camera.left = -this.camera.userData.half * aspect;
        this.camera.right = this.camera.userData.half * aspect;
      } else {
        this.camera.aspect = aspect;
      }
      this.camera.updateProjectionMatrix();
      this.renderer.setViewport(0, 0, width, height);
      this.renderer.setScissor(0, 0, width, height);
      this.renderer.render(this.pane.scene, this.camera);
    }
    this.frame = null;
    if (this.options.rotation) this.requestRender();
  }
}
