import samples from './previewPoses.json'

// Radians in the model's local axes. Never feed these display poses back
// into the scheduler, the command bridge or the duration estimator.
export const upperBody = [
  'waist_yaw', 'waist_roll', 'waist_pitch', 'head_yaw', 'ultra_head_pitch',
  ...['left', 'right'].flatMap(side =>
    ['shoulder_pitch', 'shoulder_roll', 'shoulder_yaw', 'elbow', 'wrist_roll', 'wrist_pitch', 'wrist_yaw']
      .map(joint => `${side}_${joint}`))
]
export const lowerBody = ['left', 'right'].flatMap(side =>
  ['hip_pitch', 'hip_roll', 'hip_yaw', 'knee', 'ankle_pitch', 'ankle_roll']
    .map(joint => `${side}_${joint}`))
const idle = [0, 0, 0, 0, 0, .25, .14, 0, 1, 0, 0, 0, .25, -.14, 0, 1, 0, 0, 0]
const zeroLower = new Array<number>(12).fill(0)
const identityQuat: [number, number, number, number] = [0, 0, 0, 1]

export function sampledMotion(gesture: string) {
  const key = gesture === 'photo_pose' ? 'hand_heart' : gesture
  return Object.hasOwn(samples, key) ? samples[key as keyof typeof samples] : undefined
}

export function hasLowerBody(gesture: string) {
  const clip = sampledMotion(gesture)
  return Boolean(clip?.length && clip[0].length >= 31)
}

export function motionSource(gesture: string) {
  if (!sampledMotion(gesture)) return '仅预览时长'
  return hasLowerBody(gesture) ? '全身轨迹采样' : '上身轨迹采样'
}

export function poseAt(gesture: string, progress: number | null): {
  angles: number[]
  lower: number[]
  pelvis: [number, number, number, number]
} {
  const clip = sampledMotion(gesture)
  // Timing-only resources have no recorded joint stream. Never substitute
  // a generic dance or blend real endpoint poses into an invented rest pose.
  if (!clip || progress == null) return { angles: idle, lower: zeroLower, pelvis: identityQuat }
  const at = Math.min(1, Math.max(0, progress)) * (clip.length - 1)
  const i = Math.floor(at)
  const t = at - i
  const a = clip[i], b = clip[Math.min(i + 1, clip.length - 1)]
  const lerp = (idx: number) => (a[idx] + (b[idx] - a[idx]) * t) / 1000
  const angles = Array.from({ length: 19 }, (_, j) => lerp(j))
  const lower = a.length >= 31 ? Array.from({ length: 12 }, (_, j) => lerp(19 + j)) : zeroLower
  let pelvis: [number, number, number, number] = identityQuat
  if (a.length >= 35) {
    const qx = lerp(31), qy = lerp(32), qz = lerp(33), qw = lerp(34)
    const norm = Math.hypot(qx, qy, qz, qw)
    pelvis = norm > 1e-6 ? [qx / norm, qy / norm, qz / norm, qw / norm] : identityQuat
  }
  return { angles, lower, pelvis }
}
