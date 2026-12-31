import {
  CanvasTexture, Color, DirectionalLight, Group, HemisphereLight, LinearFilter, Material, Mesh, MeshBasicMaterial,
  MeshStandardMaterial, OrthographicCamera, PlaneGeometry, Quaternion, Scene, SRGBColorSpace, Vector3, WebGLRenderer
} from 'three'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { lowerBody, poseAt, upperBody } from './robotMotion'

export type RobotFrame = {
  angle: number; close: boolean; gesture: string; progress: number | null; video?: HTMLVideoElement
}

function disposeGroup(group: Group) {
  const materials = new Set<Material>()
  group.traverse(node => {
    if (!(node instanceof Mesh)) return
    node.geometry.dispose()
    for (const m of [node.material].flat()) materials.add(m)
  })
  materials.forEach(m => m.dispose())
}

export async function createRobot(canvas: HTMLCanvasElement, signal: AbortSignal) {
  const response = await fetch('/robot-preview/a3-ultra.glb', { signal })
  if (!response.ok) throw new Error(`A3 Ultra GLB HTTP ${response.status}`)
  const { scene: robot } = await new GLTFLoader().parseAsync(await response.arrayBuffer(), '')
  if (signal.aborted) { disposeGroup(robot); return }
  const context = canvas.getContext('webgl2', { alpha: true, antialias: true, powerPreference: 'low-power' })
  if (!context) { disposeGroup(robot); return }
  const renderer = new WebGLRenderer({ canvas, context, alpha: true, antialias: true })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
  const scene = new Scene()
  const camera = new OrthographicCamera(-1, 1, 1, -1, .1, 12)
  camera.up.set(0, 0, 1)
  const light = (color: number, intensity: number, x: number, y: number, z: number) => {
    const lamp = new DirectionalLight(color, intensity)
    lamp.position.set(x, y, z)
    scene.add(lamp)
  }
  scene.add(robot, new HemisphereLight(0xe2efff, 0x727e89, 1.6))
  light(0xfff8ec, 2.25, 3, -3, 5)
  light(0xb7dbff, 1.1, 2, 4, 1)
  light(0x8af4da, 2.6, -3, 1, 3)
  const delta = new Quaternion()
  const joints = new Map<string, (angle: number) => void>()
  robot.traverse(node => {
    if (node instanceof Mesh && node.material instanceof MeshStandardMaterial) {
      node.material.color = new Color(node.material.name === 'graphite' ? 0x263140 : 0xdce4e9)
    }
    if (!node.userData.axis) return
    const axis = new Vector3().fromArray(node.userData.axis)
    const rest = node.quaternion.clone()
    joints.set(node.name, angle => node.quaternion.copy(rest).multiply(delta.setFromAxisAngle(axis, angle)))
  })

  const pelvisRestPos = robot.position.clone()
  const pelvisRestQuat = robot.quaternion.clone()
  const pelvisQuat = new Quaternion()
  const leftFoot = robot.getObjectByName('left_ankle_roll')
  const rightFoot = robot.getObjectByName('right_ankle_roll')
  const soleOffsets = [[-0.08, -0.04, -0.05], [-0.08, 0.04, -0.05], [0.12, -0.04, -0.05], [0.12, 0.04, -0.05]]
  const probe = new Vector3()
  const minSoleZ = () => {
    let lowest = Infinity
    for (const foot of [leftFoot, rightFoot]) {
      if (!foot) continue
      for (const [x, y, z] of soleOffsets) {
        probe.set(x, y, z).applyMatrix4(foot.matrixWorld)
        if (probe.z < lowest) lowest = probe.z
      }
    }
    return lowest
  }
  robot.updateMatrixWorld(true)
  const standingSoleZ = leftFoot && rightFoot ? minSoleZ() : 0

  // Use one decoded video for both the magnified view and curved head display.
  const surface = document.createElement('canvas')
  surface.width = 320
  surface.height = 144
  const paint = surface.getContext('2d')!
  const texture = new CanvasTexture(surface)
  texture.colorSpace = SRGBColorSpace
  texture.minFilter = LinearFilter
  texture.generateMipmaps = false
  const panel = new PlaneGeometry(.146, .071, 20, 4)
  const positions = panel.getAttribute('position')
  for (let i = 0; i < positions.count; i++) {
    const y = positions.getX(i), z = positions.getY(i)
    positions.setXYZ(i, .122 - 6.3 * y * y - 1.4 * z * z, y, z + .037)
  }
  const display = new Mesh(panel, new MeshBasicMaterial({ map: texture }))
  robot.getObjectByName('ultra_head_pitch')!.add(display)
  let width = 0, height = 0
  function draw(frame: RobotFrame) {
    const w = canvas.clientWidth, h = canvas.clientHeight
    if (!w || !h || signal.aborted) return
    if (w !== width || h !== height) {
      width = w
      height = h
      renderer.setSize(w, h, false)
    }
    const half = frame.close ? .59 : .99
    camera.top = half
    camera.bottom = -half
    camera.right = half * w / h
    camera.left = -camera.right
    const target = frame.close ? .205 : -.205
    camera.position.set(4 * Math.cos(frame.angle), 4 * Math.sin(frame.angle), target + .44)
    camera.lookAt(0, 0, target)
    camera.updateProjectionMatrix()
    const { angles, lower, pelvis } = poseAt(frame.gesture, frame.progress)
    upperBody.forEach((name, i) => joints.get(name)!(angles[i]))
    lowerBody.forEach((name, i) => joints.get(name)?.(lower[i]))
    robot.quaternion.copy(pelvisRestQuat).multiply(pelvisQuat.set(pelvis[0], pelvis[1], pelvis[2], pelvis[3]))
    robot.position.copy(pelvisRestPos)
    if (leftFoot && rightFoot) {
      robot.updateMatrixWorld(true)
      robot.position.z = pelvisRestPos.z + (standingSoleZ - minSoleZ())
    }
    paint.fillStyle = '#080f17'
    paint.fillRect(0, 0, 320, 144)
    if (frame.video && frame.video.readyState >= 2 && !frame.video.error) {
      paint.drawImage(frame.video, 0, 0, 320, 144)
    } else {
      paint.fillStyle = '#c9f9fd'
      for (const x of [88, 232]) {
        paint.beginPath()
        paint.roundRect(x - 14, 47, 28, 52, 12)
        paint.fill()
      }
    }
    texture.needsUpdate = true
    renderer.render(scene, camera)
  }
  return {
    draw,
    dispose() {
      texture.dispose()
      disposeGroup(robot)
      renderer.dispose()
    }
  }
}
