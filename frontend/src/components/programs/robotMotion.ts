import samples from './previewPoses.json'

// Radians in the model's local axes. Never feed these display poses back
// into the scheduler, the command bridge or the duration estimator.
export const upperBody = [
  'waist_yaw', 'waist_roll', 'waist_pitch', 'head_yaw', 'ultra_head_pitch',
  ...['left', 'right'].flatMap(side =>
    ['shoulder_pitch', 'shoulder_roll', 'shoulder_yaw', 'elbow', 'wrist_roll', 'wrist_pitch', 'wrist_yaw']
      .map(joint => `${side}_${joint}`))
]
const idle = [0, 0, 0, 0, 0, .25, .14, 0, 1, 0, 0, 0, .25, -.14, 0, 1, 0, 0, 0]

export function sampledMotion(gesture: string) {
  const key = gesture === 'photo_pose' ? 'hand_heart' : gesture
  return Object.hasOwn(samples, key) ? samples[key as keyof typeof samples] : undefined
}

export function motionSource(gesture: string) {
  return sampledMotion(gesture) ? '上身轨迹采样' : '仅预览时长'
}

export function poseAt(gesture: string, progress: number | null) {
  const clip = sampledMotion(gesture)
  // Timing-only resources have no recorded joint stream. Never substitute
  // a generic dance or blend real endpoint poses into an invented rest pose.
  if (!clip || progress == null) return { angles: idle }
  const at = Math.min(1, Math.max(0, progress)) * (clip.length - 1)
  const i = Math.floor(at)
  const a = clip[i], b = clip[Math.min(i + 1, clip.length - 1)]
  return { angles: a.map((v, j) => (v + (b[j] - v) * (at - i)) / 1000) }
}
