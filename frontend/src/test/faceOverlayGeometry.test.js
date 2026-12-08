import { describe, expect, it } from 'vitest'
import {
  clampLabelPosition,
  computeContainRect,
  formatMachineMatchTag,
  mapNormalizedBoxToContainer,
  mapNormalizedPointToContainer,
} from '../utils/faceOverlayGeometry'

describe('faceOverlayGeometry', () => {
  it('computes contain letterboxing offsets for portrait and landscape videos', () => {
    // 1080x1920 portrait video inside 800x450 16:9 container -> height-limited (scale 450/1920)
    const portraitRect = computeContainRect({
      containerWidth: 800,
      containerHeight: 450,
      mediaWidth: 1080,
      mediaHeight: 1920,
    })
    expect(portraitRect.renderedHeight).toBeCloseTo(450, 2)
    expect(portraitRect.renderedWidth).toBeCloseTo(253.125, 2)
    expect(portraitRect.offsetX).toBeCloseTo((800 - 253.125) / 2, 2)
    expect(portraitRect.offsetY).toBeCloseTo(0, 2)

    // 1280x720 landscape video inside 400x400 square -> width-limited (scale 400/1280)
    const sqRect = computeContainRect({
      containerWidth: 400,
      containerHeight: 400,
      mediaWidth: 1280,
      mediaHeight: 720,
    })
    expect(sqRect.renderedWidth).toBeCloseTo(400, 2)
    expect(sqRect.renderedHeight).toBeCloseTo(225, 2)
    expect(sqRect.offsetX).toBeCloseTo(0, 2)
    expect(sqRect.offsetY).toBeCloseTo(87.5, 2)
  })

  it('maps normalized bounding boxes and landmarks accurately inside letterboxed media', () => {
    const box = mapNormalizedBoxToContainer({
      bboxNorm: [0.2, 0.25, 0.7, 0.75],
      containerWidth: 400,
      containerHeight: 400,
      mediaWidth: 1280,
      mediaHeight: 720,
    })
    expect(box.left).toBeCloseTo(80, 2)
    expect(box.width).toBeCloseTo(200, 2)
    expect(box.top).toBeCloseTo(87.5 + 0.25 * 225, 2)
    expect(box.height).toBeCloseTo(0.5 * 225, 2)

    const pt = mapNormalizedPointToContainer({
      xNorm: 0.5,
      yNorm: 0.5,
      containerWidth: 400,
      containerHeight: 400,
      mediaWidth: 1280,
      mediaHeight: 720,
    })
    expect(pt.x).toBeCloseTo(200, 2)
    expect(pt.y).toBeCloseTo(200, 2)
  })

  it('clamps label positions inside container edges when face is near top or right border', () => {
    const topEdge = clampLabelPosition({
      boxLeft: 340,
      boxTop: 4,
      boxHeight: 80,
      labelWidth: 180,
      labelHeight: 22,
      containerWidth: 400,
      containerHeight: 300,
    })
    // Default placement places green box label directly below the face bottom edge
    expect(topEdge.placement).toBe('below')
    expect(topEdge.top).toBeGreaterThanOrEqual(84)
    expect(topEdge.left).toBeLessThanOrEqual(400 - 180 - 2)

    const normal = clampLabelPosition({
      boxLeft: 100,
      boxTop: 100,
      boxHeight: 60,
      labelWidth: 160,
      labelHeight: 22,
      containerWidth: 640,
      containerHeight: 360,
    })
    expect(normal.placement).toBe('below')
    expect(normal.top).toBe(164)
  })

  it('formats machine-match pills cleanly without percent signs and respects overlay toggles', () => {
    const candWithNameAndScore = formatMachineMatchTag({
      kind: 'candidate',
      label: 'Alice',
      score: 0.6234,
      showNames: true,
      showScore: true,
    })
    expect(candWithNameAndScore.text).toBe('Alice (0.62)')
    expect(candWithNameAndScore.text).not.toContain('%')
    expect(candWithNameAndScore.hasName).toBe(true)

    const candNameOnly = formatMachineMatchTag({
      kind: 'candidate',
      label: 'Alice',
      score: 0.6234,
      showNames: true,
      showScore: false,
    })
    expect(candNameOnly.text).toBe('Alice')
    expect(candNameOnly.hasName).toBe(true)

    const candNoName = formatMachineMatchTag({
      kind: 'candidate',
      label: 'Alice',
      score: 0.62,
      showNames: false,
      showScore: true,
    })
    expect(candNoName.text).toBe('Match (0.62)')
    expect(candNoName.text).not.toContain('Alice')
    expect(candNoName.hasName).toBe(false)

    const uncertainNamed = formatMachineMatchTag({
      kind: 'uncertain',
      label: 'Alice',
      score: 0.57,
      showNames: true,
      uncertainShowsName: true,
      showScore: false,
    })
    expect(uncertainNamed.text).toBe('Alice?')
    expect(uncertainNamed.visible).toBe(true)
    expect(uncertainNamed.hasName).toBe(true)

    expect(formatMachineMatchTag({ kind: 'no_match', showNoMatchLabel: true }).text).toBe('No match')
    expect(formatMachineMatchTag({ kind: 'no_match', showNoMatchLabel: false }).visible).toBe(false)
    expect(formatMachineMatchTag({ kind: 'low_quality' }).visible).toBe(false)
    expect(formatMachineMatchTag({ kind: 'low_quality', showNoMatchLabel: true }).text).toBe('low quality')
  })
})
