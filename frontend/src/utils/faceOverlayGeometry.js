/**
 * Pure geometry and label helpers for drawing normalized face boxes over an
 * object-fit: contain media container without clipping at container edges.
 */

export function computeContainRect({ containerWidth, containerHeight, mediaWidth, mediaHeight }) {
  const cw = Number(containerWidth) || 0
  const ch = Number(containerHeight) || 0
  if (cw <= 0 || ch <= 0) {
    return { offsetX: 0, offsetY: 0, renderedWidth: 0, renderedHeight: 0, scale: 1 }
  }
  const mw = Number(mediaWidth) || 0
  const mh = Number(mediaHeight) || 0
  if (mw <= 0 || mh <= 0) {
    return { offsetX: 0, offsetY: 0, renderedWidth: cw, renderedHeight: ch, scale: 1 }
  }
  const scale = Math.min(cw / mw, ch / mh)
  const renderedWidth = mw * scale
  const renderedHeight = mh * scale
  const offsetX = (cw - renderedWidth) / 2
  const offsetY = (ch - renderedHeight) / 2
  return { offsetX, offsetY, renderedWidth, renderedHeight, scale }
}

function clamp01(val) {
  const n = Number(val)
  if (!Number.isFinite(n)) return 0
  return Math.max(0, Math.min(1, n))
}

export function normalizeBboxNorm(bboxNorm) {
  if (Array.isArray(bboxNorm) && bboxNorm.length === 4) {
    const x1 = clamp01(bboxNorm[0])
    const y1 = clamp01(bboxNorm[1])
    const x2 = clamp01(bboxNorm[2])
    const y2 = clamp01(bboxNorm[3])
    return [Math.min(x1, x2), Math.min(y1, y2), Math.max(x1, x2), Math.max(y1, y2)]
  }
  if (bboxNorm && typeof bboxNorm === 'object') {
    if ('x' in bboxNorm && 'y' in bboxNorm && 'w' in bboxNorm && 'h' in bboxNorm) {
      const x1 = clamp01(bboxNorm.x)
      const y1 = clamp01(bboxNorm.y)
      const x2 = clamp01(x1 + Math.max(0, Number(bboxNorm.w) || 0))
      const y2 = clamp01(y1 + Math.max(0, Number(bboxNorm.h) || 0))
      return [x1, y1, x2, y2]
    }
    if ('x1' in bboxNorm && 'y1' in bboxNorm && 'x2' in bboxNorm && 'y2' in bboxNorm) {
      const x1 = clamp01(bboxNorm.x1)
      const y1 = clamp01(bboxNorm.y1)
      const x2 = clamp01(bboxNorm.x2)
      const y2 = clamp01(bboxNorm.y2)
      return [Math.min(x1, x2), Math.min(y1, y2), Math.max(x1, x2), Math.max(y1, y2)]
    }
  }
  return null
}

export function normalizePointNorm(pt) {
  if (Array.isArray(pt) && pt.length >= 2) {
    return [clamp01(pt[0]), clamp01(pt[1])]
  }
  if (pt && typeof pt === 'object' && 'x' in pt && 'y' in pt) {
    return [clamp01(pt.x), clamp01(pt.y)]
  }
  return null
}

export function mapNormalizedBoxToContainer({
  bboxNorm,
  containerWidth,
  containerHeight,
  mediaWidth,
  mediaHeight,
}) {
  const tuple = normalizeBboxNorm(bboxNorm)
  if (!tuple) return null
  const [minX, minY, maxX, maxY] = tuple
  const rect = computeContainRect({ containerWidth, containerHeight, mediaWidth, mediaHeight })
  if (rect.renderedWidth <= 0 || rect.renderedHeight <= 0) return null

  return {
    left: rect.offsetX + minX * rect.renderedWidth,
    top: rect.offsetY + minY * rect.renderedHeight,
    width: Math.max(2, (maxX - minX) * rect.renderedWidth),
    height: Math.max(2, (maxY - minY) * rect.renderedHeight),
  }
}

export function mapNormalizedPointToContainer({
  xNorm,
  yNorm,
  containerWidth,
  containerHeight,
  mediaWidth,
  mediaHeight,
}) {
  const rect = computeContainRect({ containerWidth, containerHeight, mediaWidth, mediaHeight })
  if (rect.renderedWidth <= 0 || rect.renderedHeight <= 0) return null
  return {
    x: rect.offsetX + clamp01(xNorm) * rect.renderedWidth,
    y: rect.offsetY + clamp01(yNorm) * rect.renderedHeight,
  }
}

export function clampLabelPosition({
  boxLeft,
  boxTop,
  boxHeight,
  labelWidth = 180,
  labelHeight = 24,
  containerWidth,
  containerHeight,
  gap = 4,
}) {
  const cw = Number(containerWidth) || 0
  const ch = Number(containerHeight) || 0
  const maxLeft = Math.max(2, cw - labelWidth - 2)
  const left = Math.max(2, Math.min(boxLeft, maxLeft))

  const aboveTop = boxTop - labelHeight - gap
  if (aboveTop >= 2) {
    return { left, top: aboveTop, placement: 'above' }
  }
  const belowTop = boxTop + boxHeight + gap
  if (belowTop + labelHeight <= ch - 2) {
    return { left, top: belowTop, placement: 'below' }
  }
  const insideTop = Math.max(2, Math.min(ch - labelHeight - 2, boxTop + 2))
  return { left, top: insideTop, placement: 'inside' }
}

export function formatMachineMatchTag({
  kind,
  label = null,
  score = null,
  showNames = true,
  showScore = true,
  showNoMatchLabel = true,
}) {
  if (kind === 'candidate') {
    const hasScore = showScore && score !== null && score !== undefined && Number.isFinite(Number(score))
    const simPart = hasScore
      ? `machine match - sim ${Number(score).toFixed(2)} (not a probability)`
      : 'machine match (not a probability)'
    const cleanLabel = typeof label === 'string' && label.trim() ? label.trim() : null
    const text = showNames && cleanLabel ? `${cleanLabel} — ${simPart}` : simPart
    return {
      visible: true,
      text,
      hasName: Boolean(showNames && cleanLabel),
      ariaLabel: text,
    }
  }
  if (kind === 'no_match') {
    return {
      visible: Boolean(showNoMatchLabel),
      text: showNoMatchLabel ? 'No match' : '',
      hasName: false,
      ariaLabel: showNoMatchLabel ? 'No match' : 'Face box',
    }
  }
  if (kind === 'low_quality') {
    return {
      visible: true,
      text: 'low quality',
      hasName: false,
      ariaLabel: 'low quality',
    }
  }
  return { visible: false, text: '', hasName: false, ariaLabel: 'Face box' }
}
