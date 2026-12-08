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

function toFiniteNumber(value) {
  if (value === null || value === undefined || typeof value === 'boolean') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

function clamp01(val) {
  const n = toFiniteNumber(val)
  if (n === null) return 0
  return Math.max(0, Math.min(1, n))
}

export function normalizeBboxNorm(bboxNorm) {
  if (Array.isArray(bboxNorm) && bboxNorm.length === 4) {
    const raw = bboxNorm.map(toFiniteNumber)
    if (raw.some((v) => v === null)) return null
    const x1 = clamp01(raw[0])
    const y1 = clamp01(raw[1])
    const x2 = clamp01(raw[2])
    const y2 = clamp01(raw[3])
    const minX = Math.min(x1, x2)
    const minY = Math.min(y1, y2)
    const maxX = Math.max(x1, x2)
    const maxY = Math.max(y1, y2)
    if (maxX <= minX + 1e-6 || maxY <= minY + 1e-6) return null
    return [minX, minY, maxX, maxY]
  }
  if (bboxNorm && typeof bboxNorm === 'object') {
    if ('x' in bboxNorm && 'y' in bboxNorm && 'w' in bboxNorm && 'h' in bboxNorm) {
      const rx = toFiniteNumber(bboxNorm.x)
      const ry = toFiniteNumber(bboxNorm.y)
      const rw = toFiniteNumber(bboxNorm.w)
      const rh = toFiniteNumber(bboxNorm.h)
      if (rx === null || ry === null || rw === null || rh === null || rw <= 0 || rh <= 0) {
        return null
      }
      const x1 = clamp01(rx)
      const y1 = clamp01(ry)
      const x2 = clamp01(rx + rw)
      const y2 = clamp01(ry + rh)
      if (x2 <= x1 + 1e-6 || y2 <= y1 + 1e-6) return null
      return [x1, y1, x2, y2]
    }
    if ('x1' in bboxNorm && 'y1' in bboxNorm && 'x2' in bboxNorm && 'y2' in bboxNorm) {
      const r1 = toFiniteNumber(bboxNorm.x1)
      const r2 = toFiniteNumber(bboxNorm.y1)
      const r3 = toFiniteNumber(bboxNorm.x2)
      const r4 = toFiniteNumber(bboxNorm.y2)
      if (r1 === null || r2 === null || r3 === null || r4 === null) return null
      const x1 = clamp01(r1)
      const y1 = clamp01(r2)
      const x2 = clamp01(r3)
      const y2 = clamp01(r4)
      const minX = Math.min(x1, x2)
      const minY = Math.min(y1, y2)
      const maxX = Math.max(x1, x2)
      const maxY = Math.max(y1, y2)
      if (maxX <= minX + 1e-6 || maxY <= minY + 1e-6) return null
      return [minX, minY, maxX, maxY]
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
  preferBelow = true,
  placedRects = null,
}) {
  const cw = Number(containerWidth) || 0
  const ch = Number(containerHeight) || 0
  const maxLeft = Math.max(2, cw - labelWidth - 2)
  const left = Math.max(2, Math.min(boxLeft, maxLeft))

  const belowTop = boxTop + boxHeight + gap
  const aboveTop = boxTop - labelHeight - Math.max(2, gap)
  let top
  let placement
  if (preferBelow) {
    if (belowTop + labelHeight <= ch - 2) {
      top = belowTop
      placement = 'below'
    } else if (aboveTop >= 2) {
      top = aboveTop
      placement = 'above'
    }
  } else {
    if (aboveTop >= 2) {
      top = aboveTop
      placement = 'above'
    } else if (belowTop + labelHeight <= ch - 2) {
      top = belowTop
      placement = 'below'
    }
  }
  if (top === undefined) {
    top = Math.max(2, Math.min(ch - labelHeight - 2, boxTop + boxHeight - labelHeight - 2))
    placement = 'inside'
  }

  if (Array.isArray(placedRects)) {
    const avoided = avoidLabelOverlaps(
      placedRects,
      { left, top, width: labelWidth, height: labelHeight },
      cw,
      ch,
    )
    placedRects.push({
      left: avoided.left,
      top: avoided.top,
      width: labelWidth,
      height: labelHeight,
    })
    return { left: avoided.left, top: avoided.top, placement }
  }
  return { left, top, placement }
}

export function avoidLabelOverlaps(placedRects, candidateRect, containerWidth, containerHeight) {
  const cw = Math.max(40, Number(containerWidth) || 0)
  const ch = Math.max(40, Number(containerHeight) || 0)
  const width = Math.max(24, Number(candidateRect?.width) || 80)
  const height = Math.max(16, Number(candidateRect?.height) || 22)
  let left = Math.max(2, Math.min(Number(candidateRect?.left) || 2, Math.max(2, cw - width - 2)))
  let top = Math.max(2, Math.min(Number(candidateRect?.top) || 2, Math.max(2, ch - height - 2)))

  const overlaps = (a, b) =>
    !(a.left + a.width + 2 <= b.left || b.left + b.width + 2 <= a.left || a.top + a.height + 2 <= b.top || b.top + b.height + 2 <= a.top)

  const existing = Array.isArray(placedRects) ? placedRects : []
  let guard = 0
  while (existing.some((r) => overlaps({ left, top, width, height }, r)) && guard < 10) {
    guard += 1
    const blocker = existing.find((r) => overlaps({ left, top, width, height }, r))
    if (!blocker) break
    const shiftDown = blocker.top + blocker.height + 2
    if (shiftDown + height <= ch - 2) {
      top = shiftDown
    } else {
      const shiftUp = blocker.top - height - 2
      if (shiftUp >= 2) {
        top = shiftUp
      } else {
        const shiftRight = blocker.left + blocker.width + 4
        if (shiftRight + width <= cw - 2) {
          left = shiftRight
        } else {
          break
        }
      }
    }
  }
  return { left, top }
}

export function computeResponsiveOverlayScale(containerHeight = 360, nameBarSize = 'standard') {
  const h = Number(containerHeight) || 360
  const basePx = Math.max(12, Math.min(16, Math.round(h * 0.036)))
  if (nameBarSize === 'compact') {
    const fontSizePx = Math.max(12, Math.min(14, basePx - 1))
    return { fontSizePx, barHeightPx: 20, paddingX: 6, charWidthPx: 7.2 }
  }
  if (nameBarSize === 'large') {
    const fontSizePx = Math.max(14, Math.min(20, basePx + 2))
    return { fontSizePx, barHeightPx: 28, paddingX: 10, charWidthPx: 9.0 }
  }
  const fontSizePx = Math.max(12, Math.min(17, basePx))
  return { fontSizePx, barHeightPx: 24, paddingX: 8, charWidthPx: 8.0 }
}

export function formatNeutralCaseType(caseType) {
  const raw = typeof caseType === 'string' ? caseType.trim().toLowerCase() : ''
  if (!raw || raw.includes('suspect')) return ''
  if (raw === 'missing_child') return 'missing child'
  if (raw === 'criminal') return 'criminal'
  if (raw === 'other') return 'other'
  return ''
}

export function formatMachineMatchTag({
  kind,
  label = null,
  score = null,
  showNames = true,
  showScore = false,
  showNoMatchLabel = false,
  uncertainShowsName = true,
  showCaseTypeTag = false,
  caseType = null,
}) {
  const hasScore = showScore && score !== null && score !== undefined && Number.isFinite(Number(score))
  const cleanLabel = typeof label === 'string' && label.trim() ? label.trim() : null
  const caseSuffix = showCaseTypeTag ? formatNeutralCaseType(caseType) : ''
  const appendMeta = (baseText) => {
    let out = baseText
    if (caseSuffix) {
      out = `${out} [${caseSuffix}]`
    }
    if (hasScore) {
      out = `${out} (${Number(score).toFixed(2)})`
    }
    return out
  }

  if (kind === 'candidate') {
    if (showNames && cleanLabel) {
      const text = appendMeta(cleanLabel)
      return {
        visible: true,
        text,
        fullText: text,
        hasName: true,
        ariaLabel: text,
      }
    }
    const anonText = appendMeta('Match')
    return {
      visible: true,
      text: anonText,
      fullText: anonText,
      hasName: false,
      ariaLabel: anonText,
    }
  }
  if (kind === 'uncertain' || kind === 'ambiguous') {
    if (showNames && uncertainShowsName && cleanLabel) {
      const text = appendMeta(`${cleanLabel}?`)
      return {
        visible: true,
        text,
        fullText: text,
        hasName: true,
        ariaLabel: text,
      }
    }
    const text = appendMeta('Uncertain?')
    return {
      visible: true,
      text,
      fullText: text,
      hasName: false,
      ariaLabel: text,
    }
  }
  if (kind === 'no_match') {
    return {
      visible: Boolean(showNoMatchLabel),
      text: showNoMatchLabel ? 'No match' : '',
      fullText: showNoMatchLabel ? 'No match' : '',
      hasName: false,
      ariaLabel: showNoMatchLabel ? 'No match' : 'Face box',
    }
  }
  if (kind === 'low_quality') {
    return {
      visible: Boolean(showNoMatchLabel),
      text: showNoMatchLabel ? 'low quality' : '',
      fullText: showNoMatchLabel ? 'low quality' : '',
      hasName: false,
      ariaLabel: showNoMatchLabel ? 'low quality' : 'Face box',
    }
  }
  return { visible: false, text: '', fullText: '', hasName: false, ariaLabel: 'Face box' }
}
