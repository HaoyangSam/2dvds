/**
 * 文字 grapheme 切分与纯排版决策内核（与 backend/app/core/text_graphemes.py、text_layout.py 同源）。
 * 使用显式码点范围表而非运行时 Unicode 正则属性，保证 Python 与 Node/浏览器结果跨版本逐字节一致。
 */

const EXTEND_RANGES: ReadonlyArray<readonly [number, number]> = [
  [0x0300, 0x036f], [0x0483, 0x0489], [0x0591, 0x05bd], [0x05bf, 0x05bf],
  [0x05c1, 0x05c2], [0x05c4, 0x05c5], [0x05c7, 0x05c7], [0x0610, 0x061a],
  [0x064b, 0x065f], [0x0670, 0x0670], [0x06d6, 0x06dc], [0x06df, 0x06e4],
  [0x06e7, 0x06e8], [0x06ea, 0x06ed], [0x0711, 0x0711], [0x0730, 0x074a],
  [0x07a6, 0x07b0], [0x07eb, 0x07f3], [0x0816, 0x0819], [0x081b, 0x0823],
  [0x0825, 0x0827], [0x0829, 0x082d], [0x0859, 0x085b], [0x08e3, 0x0902],
  [0x093a, 0x093a], [0x093c, 0x093c], [0x0941, 0x0948], [0x094d, 0x094d],
  [0x0951, 0x0957], [0x0962, 0x0963], [0x09bc, 0x09bc], [0x09c1, 0x09c4],
  [0x09cd, 0x09cd], [0x09e2, 0x09e3], [0x0a01, 0x0a02], [0x0a3c, 0x0a3c],
  [0x0a41, 0x0a42], [0x0a47, 0x0a48], [0x0a4b, 0x0a4d], [0x0a81, 0x0a82],
  [0x0abc, 0x0abc], [0x0ac1, 0x0ac5], [0x0ac7, 0x0ac8], [0x0acd, 0x0acd],
  [0x0b01, 0x0b01], [0x0b3c, 0x0b3c], [0x0b3f, 0x0b3f], [0x0b41, 0x0b44],
  [0x0b4d, 0x0b4d], [0x0c00, 0x0c00], [0x0c3e, 0x0c40], [0x0c46, 0x0c48],
  [0x0c4a, 0x0c4d], [0x0cbc, 0x0cbc], [0x0cbf, 0x0cbf], [0x0cc2, 0x0cc2],
  [0x0cc6, 0x0cc6], [0x0ccc, 0x0ccd], [0x0d00, 0x0d01], [0x0d3b, 0x0d3c],
  [0x0d41, 0x0d44], [0x0d4d, 0x0d4d], [0x0dca, 0x0dca], [0x0dd2, 0x0dd4],
  [0x0e31, 0x0e31], [0x0e34, 0x0e3a], [0x0e47, 0x0e4e], [0x0eb1, 0x0eb1],
  [0x0eb4, 0x0eb9], [0x0ebb, 0x0ebc], [0x0ec8, 0x0ecd], [0x0f18, 0x0f19],
  [0x0f35, 0x0f35], [0x0f37, 0x0f37], [0x0f39, 0x0f39], [0x0f71, 0x0f7e],
  [0x0f80, 0x0f84], [0x102d, 0x1030], [0x1032, 0x1037], [0x1039, 0x103a],
  [0x103d, 0x103e], [0x1058, 0x1059], [0x1712, 0x1714], [0x1732, 0x1734],
  [0x1752, 0x1753], [0x1772, 0x1773], [0x17b4, 0x17b5], [0x17b7, 0x17bd],
  [0x17c6, 0x17c6], [0x17c9, 0x17d3], [0x17dd, 0x17dd], [0x180b, 0x180e],
  [0x1885, 0x1886], [0x18a9, 0x18a9], [0x1920, 0x1922], [0x1927, 0x1928],
  [0x1932, 0x1932], [0x1939, 0x193b], [0x1a17, 0x1a18], [0x1a1b, 0x1a1b],
  [0x1a56, 0x1a56], [0x1a58, 0x1a5e], [0x1a60, 0x1a60], [0x1a62, 0x1a62],
  [0x1a65, 0x1a6c], [0x1a73, 0x1a7c], [0x1a7f, 0x1a7f], [0x1ab0, 0x1ace],
  [0x1b00, 0x1b03], [0x1b34, 0x1b34], [0x1b36, 0x1b3a], [0x1b3c, 0x1b3c],
  [0x1b42, 0x1b42], [0x1b6b, 0x1b73], [0x1dc0, 0x1dff], [0x200c, 0x200c],
  [0x20d0, 0x20f0], [0x2cef, 0x2cf1], [0x2d7f, 0x2d7f], [0x302a, 0x302f],
  [0x3099, 0x309a], [0xa66f, 0xa672], [0xa674, 0xa67d], [0xa69e, 0xa69f],
  [0xa6f0, 0xa6f1], [0xa802, 0xa802], [0xa806, 0xa806], [0xa80b, 0xa80b],
  [0xa8c4, 0xa8c5], [0xa8e3, 0xa8ea], [0xa8f8, 0xa8fa], [0xa926, 0xa92d],
  [0xa947, 0xa951], [0xa980, 0xa982], [0xa9b3, 0xa9b3], [0xa9b6, 0xa9b9],
  [0xa9bc, 0xa9bd], [0xa9e5, 0xa9e5], [0xaa29, 0xaa2e], [0xaa31, 0xaa32],
  [0xaa35, 0xaa36], [0xaa43, 0xaa43], [0xaa4c, 0xaa4c], [0xaa7c, 0xaa7d],
  [0xaab0, 0xaab0], [0xaab2, 0xaab4], [0xaab7, 0xaab8], [0xaabe, 0xaabf],
  [0xaac1, 0xaac1], [0xabe5, 0xabe5], [0xabe8, 0xabe8], [0xabed, 0xabed],
  [0xfb1e, 0xfb1e], [0xfe00, 0xfe0f], [0xfe20, 0xfe2f], [0x101fd, 0x101fd],
  [0x102e0, 0x102e0], [0x10376, 0x1037a], [0x1d167, 0x1d169], [0x1d17b, 0x1d182],
  [0x1d185, 0x1d18b], [0x1d1aa, 0x1d1ad], [0x1d242, 0x1d244], [0x1da00, 0x1da36],
  [0x1f3fb, 0x1f3ff], [0xe0020, 0xe007f], [0xe0100, 0xe01ef],
];

const SPACING_MARK_RANGES: ReadonlyArray<readonly [number, number]> = [
  [0x0903, 0x0903], [0x093b, 0x093b], [0x093e, 0x0940], [0x0949, 0x094c],
  [0x094e, 0x094f], [0x0982, 0x0983], [0x09be, 0x09c0], [0x09c7, 0x09c8],
  [0x09cb, 0x09cc], [0x0a3e, 0x0a40], [0x0a83, 0x0a83], [0x0abe, 0x0ac0],
  [0x0ac9, 0x0ac9], [0x0acb, 0x0acc], [0x0b02, 0x0b03], [0x0b3e, 0x0b3e],
  [0x0b40, 0x0b40], [0x0b47, 0x0b48], [0x0b4b, 0x0b4c], [0x0bbe, 0x0bbf],
  [0x0bc1, 0x0bc2], [0x0bc6, 0x0bc8], [0x0bca, 0x0bcc], [0x0c01, 0x0c03],
  [0x0c41, 0x0c44], [0x0c81, 0x0c83], [0x0cbe, 0x0cbe], [0x0cc0, 0x0cc1],
  [0x0cc3, 0x0cc4], [0x0cc7, 0x0cc8], [0x0cca, 0x0ccb], [0x0d02, 0x0d03],
  [0x0d3e, 0x0d40], [0x0d46, 0x0d48], [0x0d4a, 0x0d4c], [0x0d82, 0x0d83],
  [0x0dcf, 0x0dd1], [0x0dd8, 0x0ddf], [0x102b, 0x102c], [0x1031, 0x1031],
  [0x1038, 0x1038], [0x17b6, 0x17b6], [0x17be, 0x17c5], [0x17c7, 0x17c8],
];

const PREPEND_RANGES: ReadonlyArray<readonly [number, number]> = [
  [0x0600, 0x0605], [0x06dd, 0x06dd], [0x070f, 0x070f], [0x08e2, 0x08e2],
  [0x110bd, 0x110bd], [0x110cd, 0x110cd],
];

const EXTENDED_PICTOGRAPHIC_RANGES: ReadonlyArray<readonly [number, number]> = [
  [0x00a9, 0x00a9], [0x00ae, 0x00ae], [0x203c, 0x203c], [0x2049, 0x2049],
  [0x2122, 0x2122], [0x2139, 0x2139], [0x2194, 0x2199], [0x21a9, 0x21aa],
  [0x231a, 0x231b], [0x2328, 0x2328], [0x23cf, 0x23cf], [0x23e9, 0x23f3],
  [0x23f8, 0x23fa], [0x24c2, 0x24c2], [0x25aa, 0x25ab], [0x25b6, 0x25b6],
  [0x25c0, 0x25c0], [0x25fb, 0x25fe], [0x2600, 0x27bf], [0x2934, 0x2935],
  [0x2b05, 0x2b55], [0x3030, 0x3030], [0x303d, 0x303d], [0x3297, 0x3297],
  [0x3299, 0x3299], [0x1f000, 0x1faff], [0x1fc00, 0x1fffd],
];

const ZWJ = 0x200d;

function inRanges(cp: number, ranges: ReadonlyArray<readonly [number, number]>): boolean {
  let lo = 0;
  let hi = ranges.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const a = ranges[mid][0];
    const b = ranges[mid][1];
    if (cp < a) hi = mid - 1;
    else if (cp > b) lo = mid + 1;
    else return true;
  }
  return false;
}

function isExtendCp(cp: number): boolean {
  return inRanges(cp, EXTEND_RANGES);
}
function isSpacingMarkCp(cp: number): boolean {
  return inRanges(cp, SPACING_MARK_RANGES);
}
function isPrependCp(cp: number): boolean {
  return inRanges(cp, PREPEND_RANGES);
}
function isEpCp(cp: number): boolean {
  return inRanges(cp, EXTENDED_PICTOGRAPHIC_RANGES);
}
function isRiCp(cp: number): boolean {
  return cp >= 0x1f1e6 && cp <= 0x1f1ff;
}
function isControlCp(cp: number): boolean {
  return (cp >= 0 && cp <= 0x1f) || (cp >= 0x7f && cp <= 0x9f) || cp === 0x200b || cp === 0x2028 || cp === 0x2029;
}

function hangulType(cp: number): string | null {
  if ((cp >= 0x1100 && cp <= 0x1117) || (cp >= 0xa960 && cp <= 0xa97c)) return 'L';
  if ((cp >= 0x1161 && cp <= 0x1175) || (cp >= 0xd7b0 && cp <= 0xd7c6)) return 'V';
  if ((cp >= 0x11a8 && cp <= 0x11c2) || (cp >= 0xd7cb && cp <= 0xd7fb)) return 'T';
  if (cp >= 0xac00 && cp <= 0xd7a3) return (cp - 0xac00) % 28 === 0 ? 'LV' : 'LVT';
  return null;
}

function endsWithEpExtendZwj(cps: number[]): boolean {
  if (cps.length < 2 || cps[cps.length - 1] !== ZWJ) return false;
  let idx = cps.length - 2;
  while (idx >= 0 && isExtendCp(cps[idx])) idx -= 1;
  return idx >= 0 && isEpCp(cps[idx]);
}

export function graphemeClusters(text: string): string[] {
  if (!text) return [];
  const cps: number[] = [];
  for (const ch of text) cps.push(ch.codePointAt(0)!);
  const out: string[] = [];
  let curCps: number[] = [];
  let riRun = 0;
  const flush = () => {
    if (curCps.length > 0) {
      out.push(curCps.map((c) => String.fromCodePoint(c)).join(''));
      curCps = [];
      riRun = 0;
    }
  };

  for (const cp of cps) {
    if (curCps.length === 0) {
      curCps = [cp];
      riRun = isRiCp(cp) ? 1 : 0;
      continue;
    }
    const last = curCps[curCps.length - 1];
    let joinIt = false;
    if (last === 0x000d && cp === 0x000a) {
      joinIt = true;
    } else if (isControlCp(last) || isControlCp(cp)) {
      joinIt = false;
    } else {
      const lt = hangulType(last);
      const ct = hangulType(cp);
      if (lt === 'L' && (ct === 'L' || ct === 'V' || ct === 'LV' || ct === 'LVT')) joinIt = true;
      else if ((lt === 'LV' || lt === 'V') && (ct === 'V' || ct === 'T')) joinIt = true;
      else if ((lt === 'LVT' || lt === 'T') && ct === 'T') joinIt = true;
      else if (isRiCp(cp)) joinIt = riRun % 2 === 1;
      else if (isPrependCp(last)) joinIt = true;
      else if (isExtendCp(cp) || cp === ZWJ || isSpacingMarkCp(cp)) joinIt = true;
      else if (isEpCp(cp) && endsWithEpExtendZwj(curCps)) joinIt = true;
    }

    if (joinIt) {
      curCps.push(cp);
      riRun = isRiCp(cp) ? riRun + 1 : 0;
    } else {
      flush();
      curCps = [cp];
      riRun = isRiCp(cp) ? 1 : 0;
    }
  }
  flush();
  return out;
}

export function sliceGraphemes(text: string, count: number | null | undefined): string {
  if (count === null || count === undefined) return text;
  if (count <= 0) return '';
  const clusters = graphemeClusters(text);
  if (count >= clusters.length) return text;
  return clusters.slice(0, count).join('');
}

export interface TextLayoutInput {
  box_width: number;
  box_height: number;
  font_size_px: number;
  line_height_ratio: number;
  letter_spacing_px: number;
  align_horizontal: 'left' | 'center' | 'right';
  align_vertical: 'top' | 'middle' | 'bottom';
  wrap: boolean;
  overflow_policy: 'warn' | 'ellipsis';
  box_mode: 'fixed' | 'auto';
}

export interface TextLayoutSegmentOut {
  text: string;
  x_offset: number;
  width_px: number;
  source_start_char: number;
  source_end_char: number;
  is_ellipsis: boolean;
}

export interface TextLayoutLineOut {
  line_index: number;
  text: string;
  source_start_char: number;
  source_end_char: number;
  x_offset: number;
  y_offset: number;
  width_px: number;
  is_truncated: boolean;
  segments: TextLayoutSegmentOut[];
}

export interface TextLayoutResultOut {
  layout_width: number;
  layout_height: number;
  content_width_px: number;
  content_height_px: number;
  line_height_px: number;
  line_count: number;
  total_grapheme_count: number;
  rendered_grapheme_count: number;
  overflow_x: boolean;
  overflow_y: boolean;
  overflowed: boolean;
  overflow_px_x: number;
  overflow_px_y: number;
  truncated: boolean;
  truncated_graphemes: number;
  lines: TextLayoutLineOut[];
}

const EPS = 1e-6;

export function layoutTextLines(
  content: string,
  p: TextLayoutInput,
  measureFn: (s: string) => number,
): TextLayoutResultOut {
  if (p.box_width <= 0 || p.box_height <= 0 || p.font_size_px <= 0 || p.line_height_ratio <= 0) {
    throw new Error('文本框宽高、字号与行距比必须为正值');
  }
  const lineHeight = p.font_size_px * p.line_height_ratio;
  const totalGraphemes = graphemeClusters(content).length;

  const widthCache = new Map<string, number>();
  const gw = (g: string): number => {
    const hit = widthCache.get(g);
    if (hit !== undefined) return hit;
    const v = measureFn(g);
    widthCache.set(g, v);
    return v;
  };
  const lineWidth = (cls: string[]): number => {
    if (cls.length === 0) return 0;
    let sum = 0;
    for (const g of cls) sum += gw(g);
    return sum + p.letter_spacing_px * Math.max(0, cls.length - 1);
  };

  const allG = graphemeClusters(content);
  const paragraphs: Array<[string[], number]> = [];
  let curPara: string[] = [];
  let segStart = 0;
  for (let idx = 0; idx < allG.length; idx++) {
    const g = allG[idx];
    if (g === '\n' || g === '\r' || g === '\r\n') {
      paragraphs.push([curPara, segStart]);
      curPara = [];
      segStart = idx + 1;
    } else {
      curPara.push(g);
    }
  }
  paragraphs.push([curPara, segStart]);

  const rawLines: Array<[string[], number, number]> = [];
  const doWrap = Boolean(p.wrap) && p.box_mode === 'fixed';
  for (const [pg, pStart] of paragraphs) {
    if (pg.length === 0) {
      rawLines.push([[], pStart, pStart]);
      continue;
    }
    if (!doWrap) {
      rawLines.push([pg, pStart, pStart + pg.length]);
      continue;
    }
    let i = 0;
    const plen = pg.length;
    while (i < plen) {
      let j = i;
      let curW = 0;
      while (j < plen) {
        const wG = gw(pg[j]);
        const nextW = j === i ? wG : curW + p.letter_spacing_px + wG;
        if (j > i && nextW > p.box_width + EPS) break;
        curW = nextW;
        j += 1;
      }
      rawLines.push([pg.slice(i, j), pStart + i, pStart + j]);
      i = j;
    }
  }

  let naturalContentW = 0;
  for (const [cl] of rawLines) naturalContentW = Math.max(naturalContentW, lineWidth(cl));
  const naturalContentH = rawLines.length * lineHeight;

  let boxW: number;
  let boxH: number;
  let rawOx: number;
  let rawOy: number;
  if (p.box_mode === 'fixed') {
    boxW = p.box_width;
    boxH = p.box_height;
    rawOx = naturalContentW - boxW;
    rawOy = naturalContentH - boxH;
  } else {
    boxW = Math.max(naturalContentW, 1.0);
    boxH = Math.max(naturalContentH, lineHeight);
    rawOx = 0;
    rawOy = 0;
  }

  const overflowX = rawOx > EPS;
  const overflowY = rawOy > EPS;
  const overflowPxX = overflowX ? Math.max(0, rawOx) : 0;
  const overflowPxY = overflowY ? Math.max(0, rawOy) : 0;
  const overflowed = overflowX || overflowY;

  let truncated = false;
  let finalData: Array<[string[], number, number, boolean]> = rawLines.map(([cl, s0, e0]) => [cl.slice(), s0, e0, false]);

  if (overflowed && p.overflow_policy === 'ellipsis' && p.box_mode === 'fixed') {
    const maxLines = Math.max(1, Math.floor((boxH + 1e-9) / lineHeight));
    const needEllipsis = rawLines.length > maxLines || overflowX;
    if (needEllipsis) {
      const kept = finalData.slice(0, maxLines);
      const last = kept[kept.length - 1];
      const lastCl = last[0];
      const lastS = last[1];
      let lo = 0;
      let hi = lastCl.length;
      let bestK = -1;
      while (lo <= hi) {
        const mid = (lo + hi) >>> 1;
        if (lineWidth([...lastCl.slice(0, mid), '…']) <= boxW + EPS) {
          bestK = mid;
          lo = mid + 1;
        } else {
          hi = mid - 1;
        }
      }
      const k = bestK >= 0 ? bestK : 0;
      kept[kept.length - 1] = [lastCl.slice(0, k), lastS, lastS + k, true];
      finalData = kept;
      truncated = true;
    }
  }

  let renderedGraphemes = 0;
  for (const [, s0, e0] of finalData) renderedGraphemes += e0 - s0;
  const truncatedGraphemes = Math.max(0, totalGraphemes - renderedGraphemes);

  const finalContentH = finalData.length * lineHeight;
  let yStart = 0;
  if (p.align_vertical === 'top') yStart = 0;
  else if (p.align_vertical === 'middle') yStart = (boxH - finalContentH) / 2;
  else yStart = boxH - finalContentH;

  const outLines: TextLayoutLineOut[] = [];
  for (let idx = 0; idx < finalData.length; idx++) {
    const [cl, s0, e0, isTr] = finalData[idx];
    const mainText = cl.join('');
    const wLine = lineWidth(cl);
    let xOff = 0;
    if (p.align_horizontal === 'left') xOff = 0;
    else if (p.align_horizontal === 'center') xOff = (boxW - wLine) / 2;
    else xOff = boxW - wLine;
    const yOff = yStart + idx * lineHeight;

    const segments: TextLayoutSegmentOut[] = [];
    if (cl.length > 0) {
      segments.push({
        text: mainText,
        x_offset: xOff,
        width_px: wLine,
        source_start_char: s0,
        source_end_char: e0,
        is_ellipsis: false,
      });
    }
    let lineText = mainText;
    let wLineFull = wLine;
    if (isTr) {
      const ellipsisW = gw('…');
      const ellX = xOff + (cl.length > 0 ? wLine + p.letter_spacing_px : 0);
      segments.push({
        text: '…',
        x_offset: ellX,
        width_px: ellipsisW,
        source_start_char: e0,
        source_end_char: e0,
        is_ellipsis: true,
      });
      lineText = mainText + '…';
      wLineFull = lineWidth([...cl, '…']);
    }

    outLines.push({
      line_index: idx,
      text: lineText,
      source_start_char: s0,
      source_end_char: e0,
      x_offset: xOff,
      y_offset: yOff,
      width_px: wLineFull,
      is_truncated: isTr,
      segments,
    });
  }

  let contentWFinal = 0;
  for (const l of outLines) contentWFinal = Math.max(contentWFinal, l.width_px);

  return {
    layout_width: boxW,
    layout_height: boxH,
    content_width_px: contentWFinal,
    content_height_px: finalContentH,
    line_height_px: lineHeight,
    line_count: outLines.length,
    total_grapheme_count: totalGraphemes,
    rendered_grapheme_count: renderedGraphemes,
    overflow_x: overflowX,
    overflow_y: overflowY,
    overflowed: overflowed,
    overflow_px_x: overflowPxX,
    overflow_px_y: overflowPxY,
    truncated: truncated,
    truncated_graphemes: truncatedGraphemes,
    lines: outLines,
  };
}
