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
const dances: Record<string, number> = {
  simple_action_dance: 8, solo_dance_01: 13, welcome_dance_01: 26,
  wedding_celebration_01: 16, festival_dance_01: 6
}

export function sampledMotion(gesture: string) {
  const key = gesture === 'photo_pose' ? 'hand_heart' : gesture
  return Object.hasOwn(samples, key) ? samples[key as keyof typeof samples] : undefined
}

export function poseAt(gesture: string, progress: number | null) {
  if (progress == null) return { angles: idle, bend: 0 }
  const p = Math.min(1, Math.max(0, progress))
  const clip = sampledMotion(gesture)
  const angles = [...idle]
  let bend = 0
  if (clip) {
    const at = p * (clip.length - 1)
    const i = Math.floor(at)
    const a = clip[i], b = clip[Math.min(i + 1, clip.length - 1)]
    for (let j = 0; j < angles.length; j++) angles[j] = (a[j] + (b[j] - a[j]) * (at - i)) / 1000
  } else {
    // The controller-only actions have no available joint stream. These
    // illustrative poses are deterministic, including when scrubbing back.
    const phase = p * Math.PI * 2 * (dances[gesture] || 3)
    const swing = Math.sin(phase), beat = Math.cos(phase)
    function arms(left: number[], right: number[]) {
      angles.splice(5, left.length, ...left)
      angles.splice(12, right.length, ...right)
    }
    if (gesture === 'wave_hands' || gesture === 'greet_wave') {
      const wide = gesture === 'wave_hands'
      angles[3] = -.13
      arms([], [-1.7, wide ? -.85 : -.48, -.35 + swing * .47, .19, 1.35, .16 * beat, -.25 * swing])
    } else if (gesture === 'look_around') {
      angles[0] = .4 * Math.sin(2 * Math.PI * p)
      angles[3] = .7 * Math.sin(2 * Math.PI * p)
      angles[4] = -.11
    } else if (gesture === 'shrug_apology') {
      angles[4] = .15
      arms([.08, .39, .6, -.4, -1.25], [.08, -.39, -.6, -.4, 1.25])
    } else if (gesture === 'taiji_pose' || gesture === 'festival_dance_01') {
      angles[0] = .48 * swing
      angles[3] = .27 * swing
      arms([-.63 + .52 * swing, .65, -.64, .2 * beat], [-.63 - .52 * swing, -.65, .64, -.2 * beat])
      bend = .19 + .07 * beat
    } else if (Object.hasOwn(dances, gesture)) {
      const high = gesture === 'wedding_celebration_01'
      const pump = gesture === 'simple_action_dance' ? .4 : .83
      angles[0] = .29 * swing
      angles[1] = .15 * beat
      angles[3] = -.23 * swing
      arms([-.61 - pump * swing, high ? 1.42 : .65 + .48 * beat, -.5, .15 + .37 * beat],
        [-.61 + pump * swing, high ? -1.42 : -.65 + .48 * beat, .5, .15 - .37 * beat])
      bend = .13 + .12 * Math.sin(phase * 2)
    }
  }
  const edge = Math.min(1, p * (clip ? 14 : 6), (1 - p) * (clip ? 14 : 6))
  const weight = edge * edge * (3 - 2 * edge)
  return { angles: angles.map((angle, i) => idle[i] + weight * (angle - idle[i])), bend: weight * bend }
}
