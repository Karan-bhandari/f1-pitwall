<script setup>
import {
  ref,
  computed,
  watch,
  onMounted,
  onBeforeUnmount,
  nextTick,
} from "vue";
import {
  resolveComparisonColors,
  convertSpeedKmh,
  getSpeedUnitLabel,
  unitSystem,
  formatLapTime,
} from "../utils";

const props = defineProps({
  telemetryData: {
    type: Object,
    default: null,
  },
  year: {
    type: Number,
    required: true,
  },
  theme: {
    type: String,
    default: "dark",
  },
});

const emit = defineEmits(["update:playhead"]);

const CAR_LEN_M = 5.63;
const NUM_MINISECTORS = 24;

// DRS was used from 2011 through 2025; replaced by active aero in 2026+
const hasDRS = computed(() => props.year >= 2011 && props.year <= 2025);
const speedUnit = computed(() => getSpeedUnitLabel(unitSystem.value));

// Playback & UI state
const curT = ref(0);
const hoverT = ref(null);
const isPlaying = ref(false);
const speedMultiplier = ref(1);
const overlayMode = ref("minisectors"); // 'minisectors' | 'braking' | 'sectors'
const hoveredMs = ref(null);

const deltaCanvasRef = ref(null);
let rafId = null;
let lastRafTime = null;
let resizeObserver = null;
let isDraggingChart = false;

// --- Helpers ---
function lerp(a, b, f) {
  return a + (b - a) * f;
}

function fmtClock(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "0:00.00";
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${s < 10 ? "0" : ""}${s.toFixed(2)}`;
}

function binarySearchBracket(arr, val) {
  const n = arr.length;
  if (n < 2) return { idx: 0, f: 0 };
  if (val <= arr[0]) return { idx: 0, f: 0 };
  if (val >= arr[n - 1]) return { idx: n - 2, f: 1 };
  let lo = 0;
  let hi = n - 1;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (arr[mid] <= val) lo = mid;
    else hi = mid;
  }
  const span = Math.max(1e-6, arr[lo + 1] - arr[lo]);
  return { idx: lo, f: (val - arr[lo]) / span };
}

function interpArrayAt(xArr, yArr, val) {
  if (!xArr.length || !yArr.length) return 0;
  const { idx, f } = binarySearchBracket(xArr, val);
  return lerp(yArr[idx], yArr[Math.min(idx + 1, yArr.length - 1)], f);
}

// --- Core Processed Lap Model ---
const model = computed(() => {
  const data = props.telemetryData;
  if (!data?.driver1?.telemetry?.length || !data?.driver2?.telemetry?.length) {
    return null;
  }

  const raw1 = data.driver1;
  const raw2 = data.driver2;
  if (!raw1.x?.length || !raw2.x?.length) return null;

  // Colors (high-contrast algorithmic differentiation for same-team/similar colors)
  const { c1, c2, isSameTeam, d2Dash } = resolveComparisonColors(
    raw1.team_color,
    raw2.team_color,
    { fallback1: "#3671C6", fallback2: "#229971" },
  );

  const prepareRaw = (drv) => {
    const xArr = drv.x || [];
    const yArr = drv.y || [];
    const pts = [];
    for (let i = 0; i < drv.telemetry.length; i++) {
      const p = drv.telemetry[i];
      const px = xArr[i] ?? p.x;
      const py = yArr[i] ?? p.y;
      if (
        p.time !== null &&
        p.time !== undefined &&
        p.distance !== null &&
        p.distance !== undefined &&
        Number.isFinite(px) &&
        Number.isFinite(py)
      ) {
        pts.push({ p, px: Number(px), py: Number(py) });
      }
    }
    if (pts.length < 2) return null;

    const baseT = pts[0].p.time > 1 ? pts[0].p.time : 0;
    const t = [];
    const rawS = [];
    const x = [];
    const y = [];
    const spd = [];
    const thr = [];
    const brk = [];
    const gear = [];
    const drs = [];
    const rpm = [];

    let lastS = -1;
    let lastT = -1;
    for (const { p, px, py } of pts) {
      const ti = Math.max(lastT + 1e-4, p.time - baseT);
      const si = Math.max(lastS, p.distance);
      lastT = ti;
      lastS = si;
      t.push(ti);
      rawS.push(si);
      x.push(px);
      y.push(py);
      spd.push(Number(p.speed ?? 0));
      thr.push(Math.round(Number(p.throttle ?? 0)));
      brk.push(p.brake ? 1 : 0);
      gear.push(Number(p.n_gear ?? 0));
      drs.push(p.drs ? 1 : 0);
      rpm.push(Number(p.rpm ?? 0));
    }
    if (t.length < 2) return null;
    // Anchor t[0] to 0
    t[0] = 0;

    const lapTime =
      Number.isFinite(drv.lap_time_seconds) && drv.lap_time_seconds > 0
        ? drv.lap_time_seconds
        : t[t.length - 1];

    return {
      abbreviation: drv.abbreviation || "D1",
      driverNumber: drv.driver_number,
      fullName: drv.full_name || "",
      team: drv.team || "",
      lapNumber: drv.lap_number,
      lapTime,
      s1Time:
        Number.isFinite(drv.sector_1_time) && drv.sector_1_time > 0
          ? drv.sector_1_time
          : null,
      s2Time:
        Number.isFinite(drv.sector_2_time) && drv.sector_2_time > 0
          ? drv.sector_2_time
          : null,
      s3Time:
        Number.isFinite(drv.sector_3_time) && drv.sector_3_time > 0
          ? drv.sector_3_time
          : null,
      t,
      rawS,
      rawMaxS: Math.max(1, rawS[rawS.length - 1]),
      x,
      y,
      spd,
      thr,
      brk,
      gear,
      drs,
      rpm,
    };
  };

  const p1 = prepareRaw(raw1);
  const p2 = prepareRaw(raw2);
  if (!p1 || !p2) return null;

  const trackLen = Math.max(
    100,
    Number(data.circuit_info?.track_length) || Math.max(p1.rawMaxS, p2.rawMaxS),
  );

  // Determine shared S1 / S2 boundary distances along trackLen
  const hasSectors =
    p1.s1Time !== null &&
    p1.s2Time !== null &&
    p1.s3Time !== null &&
    p2.s1Time !== null &&
    p2.s2Time !== null &&
    p2.s3Time !== null;

  let s1Pos = trackLen / 3;
  let s2Pos = (2 * trackLen) / 3;

  if (hasSectors) {
    const d1S1Raw = interpArrayAt(p1.t, p1.rawS, p1.s1Time);
    const d1S2Raw = interpArrayAt(p1.t, p1.rawS, p1.s1Time + p1.s2Time);
    const d2S1Raw = interpArrayAt(p2.t, p2.rawS, p2.s1Time);
    const d2S2Raw = interpArrayAt(p2.t, p2.rawS, p2.s1Time + p2.s2Time);
    s1Pos =
      0.5 *
      ((d1S1Raw / p1.rawMaxS) * trackLen + (d2S1Raw / p2.rawMaxS) * trackLen);
    s2Pos =
      0.5 *
      ((d1S2Raw / p1.rawMaxS) * trackLen + (d2S2Raw / p2.rawMaxS) * trackLen);
    s1Pos = Math.max(50, Math.min(trackLen - 100, s1Pos));
    s2Pos = Math.max(s1Pos + 50, Math.min(trackLen - 50, s2Pos));
  }

  // Distance-drift alignment: anchor each driver's wheel-speed distance to S1/S2/Finish
  const anchorDistances = (p) => {
    const s = new Array(p.rawS.length);
    if (hasSectors) {
      const k1 = Math.max(1, interpArrayAt(p.t, p.rawS, p.s1Time));
      const k2 = Math.max(
        k1 + 1,
        interpArrayAt(p.t, p.rawS, p.s1Time + p.s2Time),
      );
      const kEnd = Math.max(k2 + 1, p.rawMaxS);
      for (let i = 0; i < p.rawS.length; i++) {
        const rs = p.rawS[i];
        if (rs <= k1) {
          s[i] = (rs / k1) * s1Pos;
        } else if (rs <= k2) {
          s[i] = s1Pos + ((rs - k1) / (k2 - k1)) * (s2Pos - s1Pos);
        } else {
          s[i] = s2Pos + ((rs - k2) / (kEnd - k2)) * (trackLen - s2Pos);
        }
      }
    } else {
      for (let i = 0; i < p.rawS.length; i++) {
        s[i] = (p.rawS[i] / p.rawMaxS) * trackLen;
      }
    }
    s[0] = 0;
    s[s.length - 1] = trackLen;
    // Guarantee strict monotonicity for binary search
    for (let i = 1; i < s.length; i++) {
      if (s[i] <= s[i - 1]) s[i] = s[i - 1] + 1e-4;
    }
    s[s.length - 1] = trackLen;
    return { ...p, s };
  };

  const d1 = anchorDistances(p1);
  const d2 = anchorDistances(p2);

  // Auto-fit & normalize (x, y) into 1000x560 SVG viewBox with Y flipped
  const allX = [...d1.x, ...d2.x];
  const allY = [...d1.y, ...d2.y];
  const turnsRaw = data.circuit_info?.turns || [];
  for (const trn of turnsRaw) {
    if (Number.isFinite(trn.x) && Number.isFinite(trn.y)) {
      allX.push(trn.x);
      allY.push(trn.y);
    }
  }

  let minX = Infinity,
    maxX = -Infinity,
    minY = Infinity,
    maxY = -Infinity;
  for (const vx of allX) {
    if (vx < minX) minX = vx;
    if (vx > maxX) maxX = vx;
  }
  for (const vy of allY) {
    if (vy < minY) minY = vy;
    if (vy > maxY) maxY = vy;
  }

  const vw = 1000;
  const vh = 560;
  const pad = 54;
  const spanX = Math.max(1, maxX - minX);
  const spanY = Math.max(1, maxY - minY);
  const scale = Math.min((vw - 2 * pad) / spanX, (vh - 2 * pad) / spanY);
  const offsetX = (vw - spanX * scale) / 2;
  const offsetY = (vh - spanY * scale) / 2;

  const toSvg = (wx, wy) => [
    offsetX + (wx - minX) * scale,
    offsetY + (maxY - wy) * scale,
  ];

  const mapCoords = (drv) => {
    const sx = new Array(drv.x.length);
    const sy = new Array(drv.y.length);
    for (let i = 0; i < drv.x.length; i++) {
      const [px, py] = toSvg(drv.x[i], drv.y[i]);
      sx[i] = px;
      sy[i] = py;
    }
    return { ...drv, svgX: sx, svgY: sy };
  };

  const m1 = mapCoords(d1);
  const m2 = mapCoords(d2);

  // Centerline uses faster driver's track path
  const ref = m1.lapTime <= m2.lapTime ? m1 : m2;
  const trackPointsStr = ref.svgX
    .map((px, i) => `${px.toFixed(1)},${ref.svgY[i].toFixed(1)}`)
    .join(" ");

  const trackPointAtS = (sVal) => {
    const clamped = Math.max(0, Math.min(trackLen, sVal));
    const { idx, f } = binarySearchBracket(ref.s, clamped);
    const next = Math.min(idx + 1, ref.s.length - 1);
    return [
      lerp(ref.svgX[idx], ref.svgX[next], f),
      lerp(ref.svgY[idx], ref.svgY[next], f),
    ];
  };

  const buildTrackArcPoints = (sA, sB) => {
    const lo = Math.max(0, Math.min(sA, sB));
    const hi = Math.min(trackLen, Math.max(sA, sB));
    const pts = [trackPointAtS(lo)];
    for (let i = 0; i < ref.s.length; i++) {
      if (ref.s[i] > lo && ref.s[i] < hi) {
        pts.push([ref.svgX[i], ref.svgY[i]]);
      }
    }
    pts.push(trackPointAtS(hi));
    return pts;
  };

  // Start/Finish direction normal & tangent
  const [sfX0, sfY0] = trackPointAtS(0);
  const [sfX1, sfY1] = trackPointAtS(Math.min(trackLen, 45));
  const dx = sfX1 - sfX0;
  const dy = sfY1 - sfY0;
  const len = Math.hypot(dx, dy) || 1;
  const tx = dx / len;
  const ty = dy / len;
  const nx = -ty;
  const ny = tx;

  // Corners on SVG map
  const corners = turnsRaw
    .filter((trn) => Number.isFinite(trn.distance))
    .map((trn) => {
      const sClamped = Math.max(0, Math.min(trackLen, trn.distance));
      const [cx, cy] =
        Number.isFinite(trn.x) && Number.isFinite(trn.y)
          ? toSvg(trn.x, trn.y)
          : trackPointAtS(sClamped);
      const [pPrevX, pPrevY] = trackPointAtS(Math.max(0, sClamped - 25));
      const [pNextX, pNextY] = trackPointAtS(Math.min(trackLen, sClamped + 25));
      const cdx = pNextX - pPrevX;
      const cdy = pNextY - pPrevY;
      const clen = Math.hypot(cdx, cdy) || 1;
      const ox = (-cdy / clen) * 20;
      const oy = (cdx / clen) * 20;
      const lbl = `T${trn.number}${trn.letter || ""}`;
      return {
        num: String(trn.number),
        label: lbl,
        s: sClamped,
        t: interpArrayAt(m1.s, m1.t, sClamped),
        x: Math.max(24, Math.min(vw - 24, cx + ox)),
        y: Math.max(18, Math.min(vh - 18, cy + oy)),
      };
    });

  // De-overlap corner pills so dense chicanes remain legible
  const placedCorners = [];
  for (const c of corners) {
    const tooClose = placedCorners.some(
      (p) => Math.hypot(p.x - c.x, p.y - c.y) < 30,
    );
    if (!tooClose) placedCorners.push(c);
  }

  // 24 Minisectors
  const minisectors = [];
  let d1MsCount = 0;
  let d2MsCount = 0;
  for (let k = 0; k < NUM_MINISECTORS; k++) {
    const msS0 = (k / NUM_MINISECTORS) * trackLen;
    const msS1 = ((k + 1) / NUM_MINISECTORS) * trackLen;
    const dt1 =
      interpArrayAt(m1.s, m1.t, msS1) - interpArrayAt(m1.s, m1.t, msS0);
    const dt2 =
      interpArrayAt(m2.s, m2.t, msS1) - interpArrayAt(m2.s, m2.t, msS0);
    const delta = dt1 - dt2;
    const winner = delta <= 0 ? 1 : 2;
    if (winner === 1) d1MsCount++;
    else d2MsCount++;

    const pts = buildTrackArcPoints(msS0, msS1)
      .map((pt) => `${pt[0].toFixed(1)},${pt[1].toFixed(1)}`)
      .join(" ");

    minisectors.push({
      id: k + 1,
      s0: msS0,
      s1: msS1,
      t0: interpArrayAt(ref.s, ref.t, msS0),
      delta,
      winner,
      pointsStr: pts,
    });
  }

  // Pre-build braking line segments in each driver's own (svgX, svgY)
  const buildBrakingSegments = (drv) => {
    const segs = [];
    for (let i = 0; i < drv.t.length - 1; i++) {
      if (drv.brk[i]) {
        segs.push({
          x1: drv.svgX[i].toFixed(1),
          y1: drv.svgY[i].toFixed(1),
          x2: drv.svgX[i + 1].toFixed(1),
          y2: drv.svgY[i + 1].toFixed(1),
        });
      }
    }
    return segs;
  };

  // Pre-build sector polylines
  const sectorArcs = [
    {
      id: 1,
      label: "S1",
      color: "#fbbf24",
      pointsStr: buildTrackArcPoints(0, s1Pos)
        .map((pt) => `${pt[0].toFixed(1)},${pt[1].toFixed(1)}`)
        .join(" "),
    },
    {
      id: 2,
      label: "S2",
      color: "#38bdf8",
      pointsStr: buildTrackArcPoints(s1Pos, s2Pos)
        .map((pt) => `${pt[0].toFixed(1)},${pt[1].toFixed(1)}`)
        .join(" "),
    },
    {
      id: 3,
      label: "S3",
      color: "#e879f9",
      pointsStr: buildTrackArcPoints(s2Pos, trackLen)
        .map((pt) => `${pt[0].toFixed(1)},${pt[1].toFixed(1)}`)
        .join(" "),
    },
  ];

  // Build Corner & Braking Breakdown Zones from circuit_info.sections (or Sectors fallback)
  const rawSections =
    Array.isArray(data.circuit_info?.sections) &&
    data.circuit_info.sections.length > 0
      ? data.circuit_info.sections
      : [
          { name: "Sector 1", start_distance: 0, end_distance: s1Pos },
          { name: "Sector 2", start_distance: s1Pos, end_distance: s2Pos },
          { name: "Sector 3", start_distance: s2Pos, end_distance: trackLen },
        ];

  const minSpeedInRange = (drv, s0, s1) => {
    let minV = Infinity;
    for (let i = 0; i < drv.s.length; i++) {
      if (drv.s[i] >= s0 && drv.s[i] <= s1 && drv.spd[i] < minV) {
        minV = drv.spd[i];
      }
    }
    return Number.isFinite(minV)
      ? minV
      : interpArrayAt(drv.s, drv.spd, (s0 + s1) / 2);
  };

  const firstBrakingS = (drv, s0, s1) => {
    const searchStart = Math.max(0, s0 - 150);
    for (let i = 0; i < drv.s.length; i++) {
      if (drv.s[i] >= searchStart && drv.s[i] <= s1 && drv.brk[i]) {
        return drv.s[i];
      }
    }
    return null;
  };

  const zones = rawSections.map((sec) => {
    const s0 = Math.max(0, Number(sec.start_distance ?? 0));
    const s1 = Math.min(trackLen, Number(sec.end_distance ?? trackLen));
    const dt1 = interpArrayAt(m1.s, m1.t, s1) - interpArrayAt(m1.s, m1.t, s0);
    const dt2 = interpArrayAt(m2.s, m2.t, s1) - interpArrayAt(m2.s, m2.t, s0);
    const brk1 = firstBrakingS(m1, s0, s1);
    const brk2 = firstBrakingS(m2, s0, s1);
    const brkDiff = brk1 !== null && brk2 !== null ? brk1 - brk2 : null;
    const entryS = Math.max(0, s0 - 80);
    return {
      name: sec.name,
      s0,
      s1,
      t: interpArrayAt(ref.s, ref.t, entryS),
      centerT: interpArrayAt(ref.s, ref.t, (s0 + s1) / 2),
      delta: dt1 - dt2,
      min1: minSpeedInRange(m1, s0, s1),
      min2: minSpeedInRange(m2, s0, s1),
      brkDiff,
    };
  });

  // Precompute timeline samples for fast canvas rendering
  const maxT = Math.max(m1.lapTime, m2.lapTime);
  const sampleCount = 240;
  const chartT = [];
  const chartSpd1 = [];
  const chartSpd2 = [];
  const chartDelta = [];
  let maxAbsDistGap = 165;
  let minDelta = -0.5;
  let maxDelta = 0.2;

  for (let i = 0; i <= sampleCount; i++) {
    const ti = (i / sampleCount) * maxT;
    chartT.push(ti);
    const s1AtT = ti >= m1.lapTime ? trackLen : interpArrayAt(m1.t, m1.s, ti);
    const s2AtT = ti >= m2.lapTime ? trackLen : interpArrayAt(m2.t, m2.s, ti);
    const leadS = Math.max(s1AtT, s2AtT);
    const del =
      interpArrayAt(m1.s, m1.t, leadS) - interpArrayAt(m2.s, m2.t, leadS);
    chartDelta.push(del);
    chartSpd1.push(
      ti >= m1.lapTime
        ? m1.spd[m1.spd.length - 1]
        : interpArrayAt(m1.t, m1.spd, ti),
    );
    chartSpd2.push(
      ti >= m2.lapTime
        ? m2.spd[m2.spd.length - 1]
        : interpArrayAt(m2.t, m2.spd, ti),
    );
    const gap = Math.abs(s1AtT - s2AtT);
    if (gap > maxAbsDistGap) maxAbsDistGap = gap;
    if (del < minDelta) minDelta = del;
    if (del > maxDelta) maxDelta = del;
  }

  const leaderDrv = m1.lapTime <= m2.lapTime ? m1 : m2;

  return {
    event: data.event || "",
    session: data.session || "",
    trackLen,
    s1Pos,
    s2Pos,
    hasSectors,
    c1,
    c2,
    isSameTeam,
    d2Dash,
    d1: m1,
    d2: m2,
    ref,
    leaderDrv,
    maxT,
    maxAbsDistGap: Math.ceil(maxAbsDistGap / 10) * 10,
    trackPointsStr,
    trackPointAtS,
    buildTrackArcPoints,
    sf: {
      x1: (sfX0 - nx * 15).toFixed(1),
      y1: (sfY0 - ny * 15).toFixed(1),
      x2: (sfX0 + nx * 15).toFixed(1),
      y2: (sfY0 + ny * 15).toFixed(1),
      labelX: (sfX0 + nx * 24).toFixed(1),
      labelY: (sfY0 + ny * 24).toFixed(1),
      arrowPts: `${(sfX0 + tx * 16 - nx * 4).toFixed(1)},${(sfY0 + ty * 16 - ny * 4).toFixed(1)} ${(sfX0 + tx * 23).toFixed(1)},${(sfY0 + ty * 23).toFixed(1)} ${(sfX0 + tx * 16 + nx * 4).toFixed(1)},${(sfY0 + ty * 16 + ny * 4).toFixed(1)}`,
    },
    corners: placedCorners,
    minisectors,
    d1MsCount,
    d2MsCount,
    brakingSegs1: buildBrakingSegments(m1),
    brakingSegs2: buildBrakingSegments(m2),
    sectorArcs,
    zones,
    chartT,
    chartSpd1,
    chartSpd2,
    chartDelta,
    minDelta: minDelta - 0.15,
    maxDelta: maxDelta + 0.15,
  };
});

// --- Instantaneous State at curT ---
function getStateAt(tVal) {
  const m = model.value;
  if (!m) return null;
  const t = Math.max(0, Math.min(m.maxT, tVal));

  const sampleCar = (drv) => {
    const fin = t >= drv.lapTime - 0.005;
    if (fin) {
      const last = drv.t.length - 1;
      return {
        fin: true,
        s: m.trackLen,
        x: drv.svgX[last],
        y: drv.svgY[last],
        spd: Math.round(drv.spd[last]),
        thr: drv.thr[last],
        brk: drv.brk[last],
        gear: drv.gear[last],
        drs: drv.drs[last],
        rpm: Math.round(drv.rpm[last]),
      };
    }
    const { idx, f } = binarySearchBracket(drv.t, t);
    const next = Math.min(idx + 1, drv.t.length - 1);
    return {
      fin: false,
      s: lerp(drv.s[idx], drv.s[next], f),
      x: lerp(drv.svgX[idx], drv.svgX[next], f),
      y: lerp(drv.svgY[idx], drv.svgY[next], f),
      spd: Math.round(lerp(drv.spd[idx], drv.spd[next], f)),
      thr: Math.round(lerp(drv.thr[idx], drv.thr[next], f)),
      brk: f < 0.5 ? drv.brk[idx] : drv.brk[next],
      gear: f < 0.5 ? drv.gear[idx] : drv.gear[next],
      drs: f < 0.5 ? drv.drs[idx] : drv.drs[next],
      rpm: Math.round(lerp(drv.rpm[idx], drv.rpm[next], f)),
    };
  };

  const car1 = sampleCar(m.d1);
  const car2 = sampleCar(m.d2);
  const leadS = Math.max(car1.s, car2.s);
  const distGap = car1.s - car2.s; // >0 => D1 ahead on track
  const timeDelta =
    interpArrayAt(m.d1.s, m.d1.t, leadS) - interpArrayAt(m.d2.s, m.d2.t, leadS); // <0 => D1 ahead in time

  return { t, car1, car2, leadS, distGap, timeDelta };
}

const state = computed(() => getStateAt(curT.value));

const prevState = computed(() => getStateAt(Math.max(0, curT.value - 0.8)));

const gapArc = computed(() => {
  const m = model.value;
  const st = state.value;
  if (!m || !st) return { points: "", showBadge: false, x: 0, y: 0, text: "" };
  const absD = Math.abs(st.distGap);
  if (absD < 4) return { points: "", showBadge: false, x: 0, y: 0, text: "" };
  const pts = m.buildTrackArcPoints(st.car2.s, st.car1.s);
  const points = pts
    .map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`)
    .join(" ");
  if (absD < 22) return { points, showBadge: false, x: 0, y: 0, text: "" };
  const mid = m.trackPointAtS((st.car1.s + st.car2.s) / 2);
  return {
    points,
    showBadge: true,
    x: mid[0].toFixed(1),
    y: (mid[1] - 18).toFixed(1),
    text: `${Math.round(absD)}m`,
  };
});

const activeCornerNum = computed(() => {
  const m = model.value;
  const st = state.value;
  if (!m || !st) return null;
  let best = null;
  let bestDist = 140;
  for (const c of m.corners) {
    const dd = Math.abs(c.s - st.leadS);
    if (dd < bestDist) {
      bestDist = dd;
      best = c.num;
    }
  }
  return best;
});

const activeSectionName = computed(() => {
  const m = model.value;
  const st = state.value;
  if (!m || !st) return "";
  if (st.car1.fin && st.car2.fin) return "Checkered Flag";
  if (st.car1.fin || st.car2.fin) {
    const finAbbr = st.car1.fin ? m.d1.abbreviation : m.d2.abbreviation;
    return `${finAbbr} Checkered Flag`;
  }
  const z = m.zones.find((zn) => st.leadS >= zn.s0 && st.leadS <= zn.s1);
  return z ? z.name : "Main Straight";
});

const activeSector = computed(() => {
  const m = model.value;
  const st = state.value;
  if (!m || !st) return 1;
  if (st.leadS < m.s1Pos) return 1;
  if (st.leadS < m.s2Pos) return 2;
  return 3;
});

const activeMinisectorIdx = computed(() => {
  const m = model.value;
  const st = state.value;
  if (!m || !st) return 0;
  return Math.min(
    NUM_MINISECTORS - 1,
    Math.floor((st.leadS / m.trackLen) * NUM_MINISECTORS),
  );
});

const leaderInfo = computed(() => {
  const m = model.value;
  const st = state.value;
  if (!m || !st) return null;
  const leader = st.timeDelta <= -0.002 ? 1 : st.timeDelta >= 0.002 ? 2 : 0;
  if (leader === 1) {
    return {
      who: 1,
      badge: st.car1.fin
        ? `${m.d1.abbreviation} FINISHED`
        : `${m.d1.abbreviation} AHEAD`,
      color: m.c1,
    };
  }
  if (leader === 2) {
    return {
      who: 2,
      badge: st.car2.fin
        ? `${m.d2.abbreviation} FINISHED`
        : `${m.d2.abbreviation} AHEAD`,
      color: m.c2,
    };
  }
  return { who: 0, badge: "START", color: null };
});

const momentumInfo = computed(() => {
  const m = model.value;
  const st = state.value;
  const prev = prevState.value;
  if (!m || !st || !prev) return { text: "Matching pace", color: null };
  if (st.car1.fin && !st.car2.fin) {
    return {
      text: `${m.d2.abbreviation} +${(curT.value - m.d1.lapTime).toFixed(2)}s to line`,
      color: m.c2,
    };
  }
  if (st.car2.fin && !st.car1.fin) {
    return {
      text: `${m.d1.abbreviation} +${(curT.value - m.d2.lapTime).toFixed(2)}s to line`,
      color: m.c1,
    };
  }
  const slope = st.timeDelta - prev.timeDelta;
  if (slope < -0.015) {
    return { text: `${m.d1.abbreviation} pulling away`, color: m.c1 };
  }
  if (slope > 0.015) {
    return { text: `${m.d2.abbreviation} closing`, color: m.c2 };
  }
  return { text: "Matching pace", color: null };
});

const tugBarStyle = computed(() => {
  const m = model.value;
  const st = state.value;
  if (!m || !st) return {};
  const absD = Math.abs(st.distGap);
  const pct = Math.min(50, (absD / m.maxAbsDistGap) * 50);
  if (st.distGap >= 0) {
    return {
      left: `${50 - pct}%`,
      width: `${pct}%`,
      backgroundColor: m.c1,
    };
  }
  return {
    left: "50%",
    width: `${pct}%`,
    backgroundColor: m.c2,
  };
});

const msReadoutText = computed(() => {
  const m = model.value;
  if (!m) return "";
  if (hoveredMs.value) {
    const ms = hoveredMs.value;
    const winAbbr = ms.winner === 1 ? m.d1.abbreviation : m.d2.abbreviation;
    return `MS ${ms.id} (${Math.round(ms.s0)}–${Math.round(ms.s1)}m): ${winAbbr} -${Math.abs(ms.delta * 1000).toFixed(0)} ms`;
  }
  return `${m.d1.abbreviation} ${m.d1MsCount} · ${m.d2.abbreviation} ${m.d2MsCount} minisectors`;
});

const sectorCards = computed(() => {
  const m = model.value;
  if (!m) return [];
  const d1s = [m.d1.s1Time, m.d1.s2Time, m.d1.s3Time];
  const d2s = [m.d2.s1Time, m.d2.s2Time, m.d2.s3Time];
  return [1, 2, 3].map((k, idx) => {
    const t1 = d1s[idx];
    const t2 = d2s[idx];
    const hasBoth = t1 !== null && t2 !== null;
    const delta = hasBoth ? t1 - t2 : null;
    return {
      id: k,
      label: `S${k}`,
      delta,
      t1Str: t1 !== null ? t1.toFixed(3) : "—",
      t2Str: t2 !== null ? t2.toFixed(3) : "—",
      winnerColor: delta === null ? null : delta <= 0 ? m.c1 : m.c2,
    };
  });
});

// --- Speed & Delta Canvas Rendering ---
function drawDeltaChart() {
  const canvas = deltaCanvasRef.value;
  const m = model.value;
  if (!canvas || !m) return;

  const rect = canvas.getBoundingClientRect();
  if (rect.width < 10 || rect.height < 10) return;

  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(300, Math.floor(rect.width));
  const h = Math.floor(rect.height);
  if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
    canvas.width = w * dpr;
    canvas.height = h * dpr;
  }

  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const cs = getComputedStyle(document.documentElement);
  const fg = cs.getPropertyValue("--text-color").trim() || "#f1f1f6";
  const muted = cs.getPropertyValue("--muted-text-color").trim() || "#9898a6";
  const border = cs.getPropertyValue("--border-color").trim() || "#2a2a3c";

  const padL = 54;
  const padR = 14;
  const padT = 22;
  const padB = 22;
  const pw = w - padL - padR;
  const ph = h - padT - padB;
  const xOf = (t) => padL + (t / m.maxT) * pw;

  const spdTop = padT;
  const spdH = ph * 0.44;
  const delTop = padT + ph * 0.56;
  const delH = ph * 0.44;

  // Top section guide ticks (up to 7 well-spaced labels)
  ctx.font = "11px 'JetBrains Mono', ui-monospace, monospace";
  let lastLabelX = -100;
  m.zones.forEach((z) => {
    const cx = xOf(z.centerT);
    if (cx - lastLabelX < 58) return;
    lastLabelX = cx;
    ctx.strokeStyle = border;
    ctx.globalAlpha = 0.45;
    ctx.beginPath();
    ctx.moveTo(cx, padT);
    ctx.lineTo(cx, h - padB);
    ctx.stroke();
    ctx.globalAlpha = 1;
    ctx.fillStyle = muted;
    ctx.textAlign = "center";
    const shortLbl = z.name.split(" · ")[0];
    ctx.fillText(shortLbl, cx, 13);
  });

  // Divider between speed & delta
  ctx.strokeStyle = border;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(padL, delTop - 7);
  ctx.lineTo(w - padR, delTop - 7);
  ctx.stroke();

  // Speed traces (converted to active unitSystem)
  const spdVals1 = m.chartSpd1.map((v) => convertSpeedKmh(v, unitSystem.value));
  const spdVals2 = m.chartSpd2.map((v) => convertSpeedKmh(v, unitSystem.value));
  const minSpd = Math.min(...spdVals1, ...spdVals2, 60);
  const maxSpd = Math.max(...spdVals1, ...spdVals2, 200);
  const ySpd = (v) =>
    spdTop + spdH - ((v - minSpd) / Math.max(10, maxSpd - minSpd)) * spdH;

  ctx.fillStyle = muted;
  ctx.textAlign = "right";
  ctx.fillText(`${Math.round(maxSpd)}`, padL - 6, spdTop + 10);
  ctx.fillText(`${Math.round(minSpd)}`, padL - 6, spdTop + spdH);

  const drawLine = (arr, color, yFn, lw = 1.8, dash = []) => {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = lw;
    ctx.setLineDash(dash);
    ctx.beginPath();
    m.chartT.forEach((ti, i) => {
      const px = xOf(ti);
      const py = yFn(arr[i]);
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();
    ctx.restore();
  };

  drawLine(spdVals2, m.c2, ySpd, 1.8, m.d2Dash);
  drawLine(spdVals1, m.c1, ySpd, 2.0);

  // Delta trace
  const dMin = m.minDelta;
  const dMax = m.maxDelta;
  const yDel = (d) => delTop + ((d - dMin) / Math.max(0.1, dMax - dMin)) * delH;
  const yZero = yDel(0);

  ctx.strokeStyle = border;
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(padL, yZero);
  ctx.lineTo(w - padR, yZero);
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.fillStyle = muted;
  ctx.textAlign = "right";
  ctx.fillText(
    "0.0s",
    padL - 6,
    Math.min(delTop + delH, Math.max(delTop + 10, yZero + 4)),
  );
  ctx.fillStyle = m.c1;
  ctx.fillText(`${dMin.toFixed(1)}s`, padL - 6, delTop + 10);

  // Fill delta areas
  for (let i = 0; i < m.chartT.length - 1; i++) {
    const x1 = xOf(m.chartT[i]);
    const x2 = xOf(m.chartT[i + 1]);
    const y1 = yDel(m.chartDelta[i]);
    const y2 = yDel(m.chartDelta[i + 1]);
    const d1Ahead = m.chartDelta[i] + m.chartDelta[i + 1] <= 0;
    ctx.fillStyle = d1Ahead ? m.c1 : m.c2;
    ctx.globalAlpha = 0.22;
    ctx.beginPath();
    ctx.moveTo(x1, yZero);
    ctx.lineTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.lineTo(x2, yZero);
    ctx.closePath();
    ctx.fill();
  }
  ctx.globalAlpha = 1;
  drawLine(m.chartDelta, fg, yDel, 1.7);

  // Sector & Leader Finish vertical markers
  const markers = [];
  if (m.hasSectors) {
    markers.push({ t: m.leaderDrv.s1Time, lbl: "S1", col: muted });
    markers.push({
      t: m.leaderDrv.s1Time + m.leaderDrv.s2Time,
      lbl: "S2",
      col: muted,
    });
  }
  markers.push({
    t: m.leaderDrv.lapTime,
    lbl: `${m.leaderDrv.abbreviation} FIN`,
    col: m.leaderDrv === m.d1 ? m.c1 : m.c2,
  });

  markers.forEach((mk) => {
    const sx = xOf(mk.t);
    ctx.strokeStyle = mk.col;
    ctx.setLineDash([2, 3]);
    ctx.beginPath();
    ctx.moveTo(sx, padT);
    ctx.lineTo(sx, h - padB);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = mk.col;
    ctx.textAlign = "center";
    ctx.fillText(mk.lbl, sx, h - 5);
  });

  // Hover guide line
  if (hoverT.value !== null) {
    const hx = xOf(hoverT.value);
    ctx.strokeStyle = muted;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(hx, padT);
    ctx.lineTo(hx, h - padB);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // Live Playhead
  const px = xOf(curT.value);
  ctx.strokeStyle = "#ef4444";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(px, padT);
  ctx.lineTo(px, h - padB);
  ctx.stroke();
  ctx.fillStyle = "#ef4444";
  ctx.beginPath();
  ctx.arc(px, padT, 3.5, 0, Math.PI * 2);
  ctx.fill();
}

const chartReadoutText = computed(() => {
  const m = model.value;
  if (!m) return "";
  const tVal = hoverT.value !== null ? hoverT.value : curT.value;
  const st = getStateAt(tVal);
  if (!st) return "";
  const s1 = Math.round(convertSpeedKmh(st.car1.spd, unitSystem.value));
  const s2 = Math.round(convertSpeedKmh(st.car2.spd, unitSystem.value));
  const prefix = hoverT.value !== null ? "Hover " : "";
  return `${prefix}t=${fmtClock(tVal)} · Δt ${st.timeDelta.toFixed(3)}s · ${m.d1.abbreviation} ${s1} / ${m.d2.abbreviation} ${s2} ${speedUnit.value}`;
});

// --- Actions ---
function emitPlayhead() {
  const st = state.value;
  if (!st) {
    emit("update:playhead", null);
    return;
  }
  emit("update:playhead", {
    time: st.t,
    d1Distance: st.car1.s,
    d2Distance: st.car2.s,
  });
}

function togglePlay() {
  const m = model.value;
  if (!m) return;
  if (curT.value >= m.maxT - 0.05) curT.value = 0;
  isPlaying.value = !isPlaying.value;
}

function resetReplay() {
  isPlaying.value = false;
  curT.value = 0;
}

function jumpToLeaderFinish() {
  const m = model.value;
  if (!m) return;
  isPlaying.value = false;
  curT.value = m.leaderDrv.lapTime;
}

function jumpToTime(t, autoPlay = false) {
  const m = model.value;
  if (!m) return;
  curT.value = Math.max(0, Math.min(m.maxT, t));
  if (autoPlay) isPlaying.value = true;
}

function tFromCanvasEvent(e) {
  const canvas = deltaCanvasRef.value;
  const m = model.value;
  if (!canvas || !m) return 0;
  const rect = canvas.getBoundingClientRect();
  const padL = 54;
  const padR = 14;
  const frac = Math.max(
    0,
    Math.min(
      1,
      (e.clientX - rect.left - padL) / Math.max(1, rect.width - padL - padR),
    ),
  );
  return frac * m.maxT;
}

function onCanvasPointerDown(e) {
  isDraggingChart = true;
  curT.value = tFromCanvasEvent(e);
}

function onCanvasPointerMove(e) {
  hoverT.value = tFromCanvasEvent(e);
  if (isDraggingChart) {
    curT.value = hoverT.value;
  } else {
    drawDeltaChart();
  }
}

function onCanvasPointerLeave() {
  hoverT.value = null;
  drawDeltaChart();
}

function onWindowPointerMove(e) {
  if (isDraggingChart) {
    curT.value = tFromCanvasEvent(e);
  }
}

function onWindowPointerUp() {
  isDraggingChart = false;
}

function onKeyDown(e) {
  if (
    e.code === "Space" &&
    !["INPUT", "BUTTON", "SELECT", "TEXTAREA"].includes(e.target?.tagName)
  ) {
    if (!model.value) return;
    e.preventDefault();
    togglePlay();
  }
}

// --- Animation Loop ---
function tick(now) {
  if (isPlaying.value && model.value) {
    if (lastRafTime !== null) {
      const dt = (now - lastRafTime) / 1000;
      const nextT = curT.value + dt * speedMultiplier.value;
      if (nextT >= model.value.maxT) {
        curT.value = model.value.maxT;
        isPlaying.value = false;
      } else {
        curT.value = nextT;
      }
    }
    lastRafTime = now;
  } else {
    lastRafTime = null;
  }
  rafId = requestAnimationFrame(tick);
}

// --- Watchers & Lifecycle ---
watch(curT, () => {
  drawDeltaChart();
  emitPlayhead();
});

watch(model, async () => {
  isPlaying.value = false;
  curT.value = 0;
  hoverT.value = null;
  await nextTick();
  drawDeltaChart();
  emitPlayhead();
});

watch([() => props.theme, unitSystem], () => {
  drawDeltaChart();
});

onMounted(() => {
  window.addEventListener("pointermove", onWindowPointerMove);
  window.addEventListener("pointerup", onWindowPointerUp);
  window.addEventListener("keydown", onKeyDown);

  if (typeof ResizeObserver !== "undefined" && deltaCanvasRef.value) {
    resizeObserver = new ResizeObserver(() => drawDeltaChart());
    resizeObserver.observe(deltaCanvasRef.value);
  }

  drawDeltaChart();
  emitPlayhead();
  rafId = requestAnimationFrame(tick);
});

onBeforeUnmount(() => {
  if (rafId !== null) cancelAnimationFrame(rafId);
  if (resizeObserver) resizeObserver.disconnect();
  window.removeEventListener("pointermove", onWindowPointerMove);
  window.removeEventListener("pointerup", onWindowPointerUp);
  window.removeEventListener("keydown", onKeyDown);
  emit("update:playhead", null);
});
</script>

<template>
  <div v-if="model && state" class="h2h-replay">
    <!-- Unified Pit-Wall Command Bar (Header + Playback Transport) -->
    <header class="panel command-bar">
      <div class="command-row-top">
        <div class="title-group">
          <h3 class="panel-title">Head-to-Head Replay</h3>
          <span class="subtitle">
            {{ model.event
            }}<template v-if="model.session"> · {{ model.session }}</template> ·
            {{ Math.round(model.trackLen).toLocaleString() }} m
          </span>
        </div>

        <div class="matchup-pills">
          <div class="driver-pill">
            <span
              class="color-bar"
              :style="{ backgroundColor: model.c1 }"
            ></span>
            <span class="drv-code"
              >{{ model.d1.abbreviation }} #{{ model.d1.driverNumber }}</span
            >
            <span class="mono drv-time">{{
              formatLapTime(model.d1.lapTime)
            }}</span>
          </div>
          <span class="vs-label">vs</span>
          <div class="driver-pill">
            <span
              class="color-bar"
              :style="{ backgroundColor: model.c2 }"
            ></span>
            <span class="drv-code"
              >{{ model.d2.abbreviation }} #{{ model.d2.driverNumber }}</span
            >
            <span class="mono drv-time">{{
              formatLapTime(model.d2.lapTime)
            }}</span>
          </div>
          <div class="delta-pill" title="Final lap time delta">
            <span class="delta-label">Δ</span>
            <span
              class="mono delta-value"
              :style="{
                color:
                  model.d1.lapTime <= model.d2.lapTime ? model.c1 : model.c2,
              }"
            >
              {{ model.leaderDrv.abbreviation }} -{{
                Math.abs(model.d2.lapTime - model.d1.lapTime).toFixed(3)
              }}s
            </span>
          </div>
        </div>
      </div>

      <div class="transport-row">
        <button
          type="button"
          class="btn-primary play-btn"
          aria-label="Play or pause replay"
          @click="togglePlay"
        >
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true">
            <template v-if="isPlaying">
              <rect
                x="6"
                y="4"
                width="4"
                height="16"
                fill="currentColor"
                stroke="none"
              />
              <rect
                x="14"
                y="4"
                width="4"
                height="16"
                fill="currentColor"
                stroke="none"
              />
            </template>
            <polygon
              v-else
              points="6 4 20 12 6 20 6 4"
              fill="currentColor"
              stroke="none"
            />
          </svg>
          <span>{{ isPlaying ? "Pause" : "Play" }}</span>
        </button>

        <button
          type="button"
          class="btn-outline"
          aria-label="Reset to start"
          @click="resetReplay"
        >
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
            <path d="M3 3v5h5" />
          </svg>
          <span class="mono">0:00</span>
        </button>

        <div class="seg-group" role="group" aria-label="Playback speed">
          <button
            v-for="spdOpt in [0.25, 0.5, 1, 2]"
            :key="spdOpt"
            type="button"
            class="seg-btn"
            :class="{ active: speedMultiplier === spdOpt }"
            :aria-pressed="String(speedMultiplier === spdOpt)"
            @click="speedMultiplier = spdOpt"
          >
            {{ spdOpt }}×
          </button>
        </div>

        <div class="scrubber-wrap">
          <span class="mono clock-cur">{{ fmtClock(curT) }}</span>
          <input
            type="range"
            min="0"
            :max="model.maxT"
            step="0.02"
            :value="curT"
            aria-label="Elapsed lap time"
            class="scrubber"
            @input="curT = parseFloat($event.target.value)"
          />
          <span class="mono clock-max">{{ fmtClock(model.maxT) }}</span>
        </div>

        <button
          type="button"
          class="btn-outline finish-btn"
          @click="jumpToLeaderFinish"
        >
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 22V4" />
            <path d="M4 4h14l-2 5 2 5H4" />
          </svg>
          <span>{{ model.leaderDrv.abbreviation }} Finish</span>
        </button>
      </div>
    </header>

    <!-- Primary Stage: Track Map (Left) | Live Advantage & Telemetry HUD (Right) -->
    <div class="primary-grid">
      <!-- Left: Track Map + Docked 24-Minisector Strip -->
      <section class="panel track-panel">
        <div class="panel-header">
          <div>
            <h4 class="section-heading">Track Position &amp; Dominance</h4>
            <p class="subtitle">
              <template v-if="overlayMode === 'minisectors'">
                24-minisector time gain · highlighted arc shows true on-track
                gap
              </template>
              <template v-else-if="overlayMode === 'braking'">
                True spatial braking zones: each driver plotted at their own
                track location
              </template>
              <template v-else> Official FIA Sectors (S1 / S2 / S3) </template>
            </p>
          </div>
          <div class="seg-group" role="group" aria-label="Track overlay">
            <button
              v-for="ov in [
                { id: 'minisectors', label: 'Minisectors' },
                { id: 'braking', label: 'Braking' },
                { id: 'sectors', label: 'Sectors' },
              ]"
              :key="ov.id"
              type="button"
              class="seg-btn"
              :class="{ active: overlayMode === ov.id }"
              :aria-pressed="String(overlayMode === ov.id)"
              @click="overlayMode = ov.id"
            >
              {{ ov.label }}
            </button>
          </div>
        </div>

        <div class="svg-wrap">
          <svg
            viewBox="0 0 1000 560"
            class="track-svg"
            role="img"
            :aria-label="`${model.event} circuit live car positions`"
          >
            <!-- Base track outline -->
            <polyline
              :points="model.trackPointsStr"
              fill="none"
              stroke="var(--border-color)"
              stroke-width="18"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
            <polyline
              :points="model.trackPointsStr"
              fill="none"
              stroke="var(--bg-color)"
              stroke-width="12"
              stroke-linecap="round"
              stroke-linejoin="round"
            />

            <!-- Overlay Layer -->
            <g v-if="overlayMode === 'minisectors'">
              <polyline
                v-for="ms in model.minisectors"
                :key="ms.id"
                :points="ms.pointsStr"
                fill="none"
                :stroke="ms.winner === 1 ? model.c1 : model.c2"
                stroke-width="6.5"
                stroke-linecap="round"
                stroke-linejoin="round"
                opacity="0.85"
              />
            </g>

            <g v-else-if="overlayMode === 'braking'">
              <line
                v-for="(seg, idx) in model.brakingSegs2"
                :key="`b2-${idx}`"
                :x1="seg.x1"
                :y1="seg.y1"
                :x2="seg.x2"
                :y2="seg.y2"
                :stroke="model.c2"
                stroke-width="11"
                stroke-linecap="round"
                opacity="0.75"
              />
              <line
                v-for="(seg, idx) in model.brakingSegs1"
                :key="`b1-${idx}`"
                :x1="seg.x1"
                :y1="seg.y1"
                :x2="seg.x2"
                :y2="seg.y2"
                :stroke="model.c1"
                stroke-width="5.5"
                stroke-linecap="round"
                opacity="0.95"
              />
            </g>

            <g v-else>
              <polyline
                v-for="sec in model.sectorArcs"
                :key="sec.id"
                :points="sec.pointsStr"
                fill="none"
                :stroke="sec.color"
                stroke-width="6.5"
                stroke-linecap="round"
                stroke-linejoin="round"
                opacity="0.88"
              />
            </g>

            <!-- Track-following gap arc -->
            <polyline
              v-if="gapArc.points"
              :points="gapArc.points"
              fill="none"
              stroke="var(--text-color)"
              stroke-width="11"
              stroke-linecap="round"
              stroke-linejoin="round"
              opacity="0.16"
            />
            <polyline
              v-if="gapArc.points"
              :points="gapArc.points"
              fill="none"
              stroke="var(--text-color)"
              stroke-width="3.5"
              stroke-dasharray="6 5"
              stroke-linecap="round"
              stroke-linejoin="round"
              opacity="0.85"
            />

            <!-- Start / Finish Line & Direction Arrow -->
            <line
              :x1="model.sf.x1"
              :y1="model.sf.y1"
              :x2="model.sf.x2"
              :y2="model.sf.y2"
              stroke="var(--text-color)"
              stroke-width="3.5"
            />
            <text
              :x="model.sf.labelX"
              :y="model.sf.labelY"
              text-anchor="middle"
              dominant-baseline="middle"
              font-size="12"
              font-weight="800"
              fill="var(--text-color)"
              class="mono"
            >
              S/F
            </text>
            <polyline
              :points="model.sf.arrowPts"
              fill="none"
              stroke="var(--text-color)"
              stroke-width="1.8"
              stroke-linecap="round"
              stroke-linejoin="round"
            />

            <!-- Clickable Corner Badges -->
            <g
              v-for="c in model.corners"
              :key="c.label"
              class="corner-pill"
              @click="jumpToTime(c.t)"
            >
              <rect
                :x="c.x - 16"
                :y="c.y - 10"
                width="32"
                height="20"
                rx="10"
                fill="var(--card-bg-color)"
                :stroke="
                  activeCornerNum === c.num
                    ? 'var(--primary-color)'
                    : 'var(--border-color)'
                "
                :stroke-width="activeCornerNum === c.num ? 2 : 1.2"
              />
              <text
                :x="c.x"
                :y="c.y + 4"
                text-anchor="middle"
                font-size="11"
                font-weight="700"
                :fill="
                  activeCornerNum === c.num
                    ? 'var(--text-color)'
                    : 'var(--muted-text-color)'
                "
                class="mono"
              >
                {{ c.label }}
              </text>
            </g>

            <!-- Midpoint distance pill along track arc -->
            <g
              v-if="gapArc.showBadge"
              :transform="`translate(${gapArc.x}, ${gapArc.y})`"
            >
              <rect
                x="-28"
                y="-11"
                width="56"
                height="22"
                rx="11"
                fill="var(--card-bg-color)"
                stroke="var(--text-color)"
                stroke-width="1.2"
              />
              <text
                y="4"
                text-anchor="middle"
                font-size="12"
                font-weight="800"
                fill="var(--text-color)"
                class="mono"
              >
                {{ gapArc.text }}
              </text>
            </g>

            <!-- Car 2 Marker -->
            <g
              :transform="`translate(${state.car2.x.toFixed(1)}, ${state.car2.y.toFixed(1)})`"
            >
              <circle
                r="12.5"
                fill="none"
                :stroke="
                  state.car2.fin
                    ? '#10b981'
                    : state.car2.brk
                      ? '#ef4444'
                      : '#10b981'
                "
                stroke-width="2.5"
                :opacity="
                  state.car2.fin || state.car2.brk || (hasDRS && state.car2.drs)
                    ? 0.92
                    : 0
                "
              />
              <circle
                r="9"
                :fill="model.c2"
                stroke="#ffffff"
                stroke-width="2.5"
              />
              <g transform="translate(0, -24)">
                <rect
                  x="-23"
                  y="-10"
                  width="46"
                  height="19"
                  rx="5"
                  :fill="model.c2"
                  stroke="#ffffff"
                  stroke-width="1.2"
                />
                <text
                  y="4"
                  text-anchor="middle"
                  font-size="12"
                  font-weight="800"
                  fill="#ffffff"
                  class="mono"
                >
                  {{ model.d2.abbreviation }}
                </text>
              </g>
            </g>

            <!-- Car 1 Marker -->
            <g
              :transform="`translate(${state.car1.x.toFixed(1)}, ${state.car1.y.toFixed(1)})`"
            >
              <circle
                r="12.5"
                fill="none"
                :stroke="
                  state.car1.fin
                    ? '#10b981'
                    : state.car1.brk
                      ? '#ef4444'
                      : '#10b981'
                "
                stroke-width="2.5"
                :opacity="
                  state.car1.fin || state.car1.brk || (hasDRS && state.car1.drs)
                    ? 0.92
                    : 0
                "
              />
              <circle
                r="9"
                :fill="model.c1"
                stroke="#ffffff"
                stroke-width="2.5"
              />
              <g transform="translate(0, 24)">
                <rect
                  x="-23"
                  y="-10"
                  width="46"
                  height="19"
                  rx="5"
                  :fill="model.c1"
                  stroke="#ffffff"
                  stroke-width="1.2"
                />
                <text
                  y="4"
                  text-anchor="middle"
                  font-size="12"
                  font-weight="800"
                  fill="#ffffff"
                  class="mono"
                >
                  {{ model.d1.abbreviation }}
                </text>
              </g>
            </g>
          </svg>
        </div>

        <!-- Docked 24-Minisector Bar + Legend -->
        <div class="ms-footer">
          <div class="ms-legend-row">
            <div class="legend-items">
              <template v-if="overlayMode === 'sectors'">
                <span class="legend-item"
                  ><span
                    class="legend-swatch"
                    style="background: #fbbf24"
                  ></span>
                  S1</span
                >
                <span class="legend-item"
                  ><span
                    class="legend-swatch"
                    style="background: #38bdf8"
                  ></span>
                  S2</span
                >
                <span class="legend-item"
                  ><span
                    class="legend-swatch"
                    style="background: #e879f9"
                  ></span>
                  S3</span
                >
              </template>
              <template v-else>
                <span class="legend-item">
                  <span
                    class="legend-swatch"
                    :style="{ backgroundColor: model.c1 }"
                  ></span>
                  {{ model.d1.abbreviation }}
                  {{ overlayMode === "braking" ? "braking" : "faster" }}
                </span>
                <span class="legend-item">
                  <span
                    class="legend-swatch"
                    :style="{ backgroundColor: model.c2 }"
                  ></span>
                  {{ model.d2.abbreviation }}
                  {{ overlayMode === "braking" ? "braking" : "faster" }}
                </span>
              </template>
            </div>
            <div class="mono ms-readout">{{ msReadoutText }}</div>
          </div>

          <div class="ms-bar" aria-label="24 minisectors">
            <button
              v-for="(ms, idx) in model.minisectors"
              :key="ms.id"
              type="button"
              class="ms-cell"
              :style="{
                backgroundColor: ms.winner === 1 ? model.c1 : model.c2,
                opacity: idx <= activeMinisectorIdx ? 1 : 0.28,
                outline:
                  idx === activeMinisectorIdx
                    ? '2px solid var(--text-color)'
                    : 'none',
              }"
              :aria-label="`Minisector ${ms.id}: ${ms.winner === 1 ? model.d1.abbreviation : model.d2.abbreviation} gained ${Math.abs(ms.delta * 1000).toFixed(0)} ms`"
              @click="jumpToTime(ms.t0)"
              @mouseenter="hoveredMs = ms"
              @mouseleave="hoveredMs = null"
            ></button>
          </div>
        </div>
      </section>

      <!-- Right: Live Advantage + Side-by-Side Telemetry HUD -->
      <section class="panel hud-panel">
        <!-- Block 1: Live Advantage -->
        <div class="hud-block">
          <div class="hud-top-row">
            <div class="hud-leader-wrap">
              <span
                class="leader-badge"
                :style="
                  leaderInfo.color
                    ? { backgroundColor: leaderInfo.color, color: '#ffffff' }
                    : {
                        backgroundColor: 'var(--item-bg-color)',
                        color: 'var(--text-color)',
                      }
                "
              >
                {{ leaderInfo.badge }}
              </span>
              <span class="active-zone">{{ activeSectionName }}</span>
            </div>
            <span
              class="mono momentum-badge"
              :style="{
                color: momentumInfo.color || 'var(--muted-text-color)',
              }"
            >
              {{ momentumInfo.text }}
            </span>
          </div>

          <div class="metrics-grid">
            <div class="metric-cell">
              <div class="metric-label">Time Gap</div>
              <div
                class="mono metric-value"
                :style="{ color: leaderInfo.color || 'var(--text-color)' }"
              >
                {{
                  state.timeDelta < -0.0005
                    ? "-"
                    : state.timeDelta > 0.0005
                      ? "+"
                      : ""
                }}{{ Math.abs(state.timeDelta).toFixed(3) }}s
              </div>
            </div>
            <div class="metric-cell metric-border">
              <div class="metric-label">On-Track Gap</div>
              <div
                class="mono metric-value"
                :style="{ color: leaderInfo.color || 'var(--text-color)' }"
              >
                {{ Math.abs(state.distGap).toFixed(0) }} m
              </div>
            </div>
            <div class="metric-cell metric-border">
              <div class="metric-label">Car Lengths</div>
              <div class="mono metric-value">
                {{ (Math.abs(state.distGap) / CAR_LEN_M).toFixed(1) }}×
              </div>
            </div>
          </div>

          <div class="tug-wrap">
            <div class="tug-track">
              <div class="tug-center"></div>
              <div class="tug-fill" :style="tugBarStyle"></div>
            </div>
            <div class="mono tug-labels">
              <span :style="{ color: model.c1, fontWeight: 600 }"
                >{{ model.d1.abbreviation }} (-{{ model.maxAbsDistGap }}m)</span
              >
              <span>0m</span>
              <span :style="{ color: model.c2, fontWeight: 600 }"
                >(+{{ model.maxAbsDistGap }}m) {{ model.d2.abbreviation }}</span
              >
            </div>
          </div>
        </div>

        <!-- Block 2: Side-by-Side Live Telemetry -->
        <div class="hud-block hud-divider">
          <div class="hud-telem-header">
            <h4 class="section-heading">Live Telemetry</h4>
            <span
              class="mono speed-diff"
              :style="{
                color:
                  state.car1.spd > state.car2.spd
                    ? model.c1
                    : state.car2.spd > state.car1.spd
                      ? model.c2
                      : 'var(--muted-text-color)',
              }"
            >
              <template v-if="state.car1.spd === state.car2.spd">
                Δ 0 {{ speedUnit }}
              </template>
              <template v-else-if="state.car1.spd > state.car2.spd">
                {{ model.d1.abbreviation }} +{{
                  Math.round(
                    convertSpeedKmh(
                      state.car1.spd - state.car2.spd,
                      unitSystem.value,
                    ),
                  )
                }}
                {{ speedUnit }}
              </template>
              <template v-else>
                {{ model.d2.abbreviation }} +{{
                  Math.round(
                    convertSpeedKmh(
                      state.car2.spd - state.car1.spd,
                      unitSystem.value,
                    ),
                  )
                }}
                {{ speedUnit }}
              </template>
            </span>
          </div>

          <div class="car-cols">
            <div
              v-for="item in [
                {
                  drv: model.d1,
                  car: state.car1,
                  color: model.c1,
                  bordered: false,
                },
                {
                  drv: model.d2,
                  car: state.car2,
                  color: model.c2,
                  bordered: true,
                },
              ]"
              :key="item.drv.driverNumber"
              class="car-col"
              :class="{ 'car-col-border': item.bordered }"
            >
              <div class="car-col-head">
                <span class="car-name">
                  <span
                    class="color-bar"
                    :style="{ backgroundColor: item.color }"
                  ></span>
                  {{ item.drv.abbreviation }}
                </span>
                <span v-if="item.car.fin" class="fin-tag">
                  <svg class="ico" viewBox="0 0 24 24" aria-hidden="true">
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                  <span>FINISHED</span>
                </span>
              </div>

              <div class="car-speed-row">
                <span class="mono car-speed">
                  {{
                    Math.round(convertSpeedKmh(item.car.spd, unitSystem.value))
                  }}
                  <span class="speed-unit">{{ speedUnit }}</span>
                </span>
                <span class="mono car-gear">
                  G{{ item.car.gear }} · {{ (item.car.rpm / 1000).toFixed(1) }}k
                </span>
              </div>

              <div class="thr-wrap">
                <div class="thr-label-row">
                  <span>Throttle</span>
                  <span class="mono thr-val">{{ item.car.thr }}%</span>
                </div>
                <div class="thr-track">
                  <div
                    class="thr-fill"
                    :style="{ width: `${item.car.thr}%` }"
                  ></div>
                </div>
              </div>

              <div class="leds-row mono">
                <span class="led-item" :class="{ 'led-brk-on': item.car.brk }">
                  <span
                    class="led-dot"
                    :style="{
                      backgroundColor: item.car.brk
                        ? '#ef4444'
                        : 'var(--border-color)',
                    }"
                  ></span>
                  BRK
                </span>
                <span
                  v-if="hasDRS"
                  class="led-item"
                  :class="{ 'led-drs-on': item.car.drs }"
                >
                  <span
                    class="led-dot"
                    :style="{
                      backgroundColor: item.car.drs
                        ? '#10b981'
                        : 'var(--border-color)',
                    }"
                  ></span>
                  DRS
                </span>
              </div>
            </div>
          </div>
        </div>

        <!-- Block 3: Official Sector Splits -->
        <div class="hud-divider sectors-strip">
          <div
            v-for="(sec, idx) in sectorCards"
            :key="sec.id"
            class="sector-cell"
            :class="{ 'sector-border': idx > 0 }"
            :style="{ opacity: activeSector === sec.id ? 1 : 0.6 }"
          >
            <div class="sector-top">
              <span class="sector-lbl">{{ sec.label }}</span>
              <span
                v-if="sec.delta !== null"
                class="mono sector-delta"
                :style="{ color: sec.winnerColor }"
              >
                {{ sec.delta <= 0 ? "-" : "+"
                }}{{ Math.abs(sec.delta).toFixed(3) }}s
              </span>
              <span v-else class="mono sector-delta muted">—</span>
            </div>
            <div class="mono sector-times">
              {{ sec.t1Str }} / {{ sec.t2Str }}
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- Synced Speed & Time Delta Scrubber Canvas -->
    <section class="panel chart-panel">
      <div class="chart-header">
        <div class="title-group">
          <h4 class="section-heading">Speed &amp; Time Delta (Δt)</h4>
          <span class="subtitle"
            >Click or drag to scrub · hover to inspect</span
          >
        </div>
        <div class="mono chart-readout">{{ chartReadoutText }}</div>
      </div>
      <div class="canvas-wrap">
        <canvas
          ref="deltaCanvasRef"
          class="delta-canvas"
          @pointerdown="onCanvasPointerDown"
          @pointermove="onCanvasPointerMove"
          @pointerleave="onCanvasPointerLeave"
        ></canvas>
      </div>
    </section>

    <!-- Corner & Braking Breakdown Table -->
    <section class="panel table-panel">
      <div class="table-header">
        <h4 class="section-heading">Corner &amp; Braking Breakdown</h4>
        <span class="subtitle">Click any row to watch that section</span>
      </div>
      <div class="table-scroll">
        <table class="zone-table">
          <thead>
            <tr>
              <th>Track Section</th>
              <th>Section Δt</th>
              <th>Min Apex Speed</th>
              <th>Braking Point</th>
              <th class="text-right">Action</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="z in model.zones"
              :key="z.name"
              class="zone-row"
              @click="jumpToTime(z.t, true)"
            >
              <td class="zone-name">{{ z.name }}</td>
              <td class="mono">
                <span
                  class="delta-val"
                  :style="{ color: z.delta <= 0 ? model.c1 : model.c2 }"
                >
                  {{
                    z.delta <= 0 ? model.d1.abbreviation : model.d2.abbreviation
                  }}
                  -{{ Math.abs(z.delta).toFixed(3) }}s
                </span>
              </td>
              <td class="mono">
                <span :style="{ color: model.c1, fontWeight: 700 }">
                  {{ Math.round(convertSpeedKmh(z.min1, unitSystem.value)) }}
                </span>
                <span class="muted"> / </span>
                <span :style="{ color: model.c2, fontWeight: 700 }">
                  {{ Math.round(convertSpeedKmh(z.min2, unitSystem.value)) }}
                </span>
                <span class="muted"> {{ speedUnit }}</span>
              </td>
              <td>
                <span v-if="z.brkDiff === null" class="muted">Flat / Lift</span>
                <span
                  v-else
                  class="mono brk-val"
                  :style="{ color: z.brkDiff > 0 ? model.c1 : model.c2 }"
                >
                  {{
                    z.brkDiff > 0
                      ? model.d1.abbreviation
                      : model.d2.abbreviation
                  }}
                  {{ Math.abs(z.brkDiff).toFixed(1) }}m deeper
                </span>
              </td>
              <td class="text-right">
                <button
                  type="button"
                  class="btn-outline watch-btn"
                  @click.stop="jumpToTime(z.t, true)"
                >
                  <svg class="ico" viewBox="0 0 24 24" aria-hidden="true">
                    <polygon
                      points="6 4 20 12 6 20 6 4"
                      fill="currentColor"
                      stroke="none"
                    />
                  </svg>
                  <span>Watch</span>
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>

<style scoped>
.h2h-replay {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  margin-bottom: 1.75rem;
}

.mono {
  font-family:
    "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas,
    monospace;
  font-variant-numeric: tabular-nums;
}

.ico {
  width: 14px;
  height: 14px;
  stroke: currentColor;
  stroke-width: 1.75;
  fill: none;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex-shrink: 0;
}

.panel {
  background: var(--card-bg-color);
  border: 1px solid var(--border-color);
  border-radius: 12px;
  padding: 1rem 1.15rem;
}

.command-bar {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.command-row-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding-bottom: 0.75rem;
  border-bottom: 1px solid var(--border-color);
}

.title-group {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.35rem 0.65rem;
}

.panel-title {
  font-size: 1rem;
  font-weight: 700;
  color: var(--text-color);
  margin: 0;
}

.section-heading {
  font-size: 0.9rem;
  font-weight: 700;
  color: var(--text-color);
  margin: 0;
}

.subtitle {
  font-size: 0.75rem;
  color: var(--muted-text-color);
  margin: 0;
}

.muted {
  color: var(--muted-text-color);
}

.matchup-pills {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.75rem;
}

.driver-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  padding: 0.3rem 0.6rem;
  border-radius: 6px;
  border: 1px solid var(--border-color);
  background: var(--bg-color);
}

.color-bar {
  width: 8px;
  height: 14px;
  border-radius: 2px;
  flex-shrink: 0;
}

.drv-code {
  font-weight: 700;
}

.drv-time {
  font-weight: 600;
  padding-left: 0.45rem;
  border-left: 1px solid var(--border-color);
}

.delta-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0.3rem 0.6rem;
  border-radius: 6px;
  border: 1px solid var(--border-color);
  background: var(--item-bg-color);
}

.delta-label {
  font-weight: 700;
  color: var(--muted-text-color);
}

.delta-value {
  font-weight: 800;
}

.vs-label {
  color: var(--muted-text-color);
  font-weight: 500;
}

.transport-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}

.btn-primary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.4rem;
  padding: 0.42rem 0.75rem;
  border-radius: 6px;
  font-size: 0.75rem;
  font-weight: 700;
  background: var(--primary-color);
  color: #ffffff;
  border: none;
  cursor: pointer;
  min-width: 78px;
  transition: opacity 0.15s ease;
}

.btn-primary:hover {
  opacity: 0.9;
}

.btn-outline {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0.4rem 0.65rem;
  border-radius: 6px;
  font-size: 0.75rem;
  font-weight: 600;
  background: transparent;
  color: var(--text-color);
  border: 1px solid var(--border-color);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease;
}

.btn-outline:hover {
  background: var(--item-bg-color);
}

.seg-group {
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--border-color);
  border-radius: 6px;
  overflow: hidden;
  font-size: 0.75rem;
}

.seg-btn {
  padding: 0.4rem 0.55rem;
  background: transparent;
  color: var(--text-color);
  border: none;
  border-left: 1px solid var(--border-color);
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.seg-btn:first-child {
  border-left: none;
}

.seg-btn:hover {
  background: var(--item-bg-color);
}

.seg-btn.active {
  background: var(--item-bg-color);
  font-weight: 700;
}

.scrubber-wrap {
  flex: 1;
  min-width: 160px;
  display: flex;
  align-items: center;
  gap: 0.6rem;
}

.clock-cur {
  font-size: 0.75rem;
  font-weight: 700;
  width: 3.6rem;
  text-align: right;
}

.clock-max {
  font-size: 0.75rem;
  color: var(--muted-text-color);
  width: 3.6rem;
}

.scrubber {
  width: 100%;
  accent-color: var(--primary-color);
  cursor: pointer;
}

/* Primary 12-col stage */
.primary-grid {
  display: grid;
  grid-template-columns: minmax(0, 7fr) minmax(0, 5fr);
  gap: 1rem;
  align-items: stretch;
}

.track-panel {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 0.75rem;
}

.panel-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding-bottom: 0.65rem;
  border-bottom: 1px solid var(--border-color);
}

.svg-wrap {
  width: 100%;
}

.track-svg {
  width: 100%;
  height: auto;
  display: block;
  user-select: none;
}

.corner-pill {
  cursor: pointer;
}

.ms-footer {
  padding-top: 0.65rem;
  border-top: 1px solid var(--border-color);
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.ms-legend-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  font-size: 0.75rem;
}

.legend-items {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.75rem;
  color: var(--muted-text-color);
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
}

.legend-swatch {
  width: 12px;
  height: 6px;
  border-radius: 2px;
  display: inline-block;
}

.ms-readout {
  font-weight: 600;
  color: var(--text-color);
}

.ms-bar {
  display: grid;
  grid-template-columns: repeat(24, minmax(0, 1fr));
  gap: 4px;
}

.ms-cell {
  height: 20px;
  border: none;
  border-radius: 3px;
  cursor: pointer;
  transition:
    transform 0.15s ease,
    opacity 0.15s ease;
}

.ms-cell:hover {
  transform: scaleY(1.25);
}

/* HUD Panel */
.hud-panel {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 0.9rem;
}

.hud-block {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.hud-divider {
  padding-top: 0.75rem;
  border-top: 1px solid var(--border-color);
}

.hud-top-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding-bottom: 0.65rem;
  border-bottom: 1px solid var(--border-color);
}

.hud-leader-wrap {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  min-width: 0;
}

.leader-badge {
  padding: 0.2rem 0.5rem;
  border-radius: 4px;
  font-size: 0.72rem;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  flex-shrink: 0;
}

.active-zone {
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--muted-text-color);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.momentum-badge {
  font-size: 0.75rem;
  font-weight: 700;
  flex-shrink: 0;
}

.metrics-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.5rem;
}

.metric-border {
  border-left: 1px solid var(--border-color);
  padding-left: 0.75rem;
}

.metric-label {
  font-size: 0.75rem;
  color: var(--muted-text-color);
}

.metric-value {
  font-size: 1.35rem;
  font-weight: 800;
  letter-spacing: -0.02em;
  margin-top: 0.15rem;
}

.tug-wrap {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.tug-track {
  position: relative;
  height: 8px;
  border-radius: 9999px;
  background: var(--item-bg-color);
  overflow: hidden;
}

.tug-center {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 50%;
  width: 1px;
  background: var(--text-color);
  opacity: 0.4;
  z-index: 2;
}

.tug-fill {
  position: absolute;
  top: 0;
  bottom: 0;
  transition: all 0.075s linear;
}

.tug-labels {
  display: flex;
  justify-content: space-between;
  font-size: 0.72rem;
  color: var(--muted-text-color);
}

.hud-telem-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 0.75rem;
}

.speed-diff {
  font-weight: 700;
}

.car-cols {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.75rem;
  font-size: 0.75rem;
}

.car-col {
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
}

.car-col-border {
  border-left: 1px solid var(--border-color);
  padding-left: 0.75rem;
}

.car-col-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.car-name {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  font-weight: 700;
}

.fin-tag {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  font-size: 0.72rem;
  font-weight: 700;
  color: #10b981;
}

.car-speed-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.35rem;
}

.car-speed {
  font-size: 1.45rem;
  font-weight: 800;
  line-height: 1;
}

.speed-unit {
  font-size: 0.7rem;
  font-weight: 600;
  color: var(--muted-text-color);
}

.car-gear {
  color: var(--muted-text-color);
}

.thr-wrap {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}

.thr-label-row {
  display: flex;
  justify-content: space-between;
  color: var(--muted-text-color);
}

.thr-val {
  font-weight: 600;
  color: var(--text-color);
}

.thr-track {
  height: 8px;
  border-radius: 9999px;
  background: var(--item-bg-color);
  overflow: hidden;
}

.thr-fill {
  height: 100%;
  background: #10b981;
  transition: width 0.075s linear;
}

.leds-row {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding-top: 0.15rem;
}

.led-item {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  color: var(--muted-text-color);
}

.led-brk-on {
  color: #ef4444;
  font-weight: 700;
}

.led-drs-on {
  color: #10b981;
  font-weight: 700;
}

.led-dot {
  width: 7px;
  height: 7px;
  border-radius: 9999px;
  display: inline-block;
}

.sectors-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  font-size: 0.75rem;
}

.sector-cell {
  padding-right: 0.6rem;
  transition: opacity 0.15s ease;
}

.sector-border {
  border-left: 1px solid var(--border-color);
  padding-left: 0.6rem;
}

.sector-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-weight: 700;
}

.sector-times {
  color: var(--muted-text-color);
  margin-top: 0.15rem;
}

/* Canvas Scrubber */
.chart-panel {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.chart-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  font-size: 0.75rem;
}

.chart-readout {
  font-weight: 600;
  color: var(--muted-text-color);
}

.canvas-wrap {
  width: 100%;
}

.delta-canvas {
  width: 100%;
  height: 208px;
  display: block;
  cursor: crosshair;
}

/* Breakdown Table */
.table-panel {
  display: flex;
  flex-direction: column;
  gap: 0.65rem;
}

.table-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
}

.table-scroll {
  overflow-x: auto;
}

.zone-table {
  width: 100%;
  border-collapse: collapse;
  text-align: left;
  font-size: 0.75rem;
}

.zone-table th {
  padding: 0.5rem 0.75rem;
  border-bottom: 1px solid var(--border-color);
  color: var(--muted-text-color);
  font-weight: 600;
}

.zone-table th:first-child {
  padding-left: 0;
}

.zone-table th:last-child {
  padding-right: 0;
}

.zone-row {
  border-bottom: 1px solid var(--border-color);
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.zone-row:last-child {
  border-bottom: none;
}

.zone-row:hover {
  background: var(--item-bg-color);
}

.zone-row td {
  padding: 0.6rem 0.75rem;
}

.zone-row td:first-child {
  padding-left: 0;
}

.zone-row td:last-child {
  padding-right: 0;
}

.zone-name {
  font-weight: 600;
}

.delta-val,
.brk-val {
  font-weight: 700;
}

.text-right {
  text-align: right;
}

.watch-btn {
  padding: 0.25rem 0.5rem;
}

@media (max-width: 1024px) {
  .primary-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .panel {
    padding: 0.85rem;
  }
  .metric-value {
    font-size: 1.15rem;
  }
  .car-speed {
    font-size: 1.25rem;
  }
}

@media (prefers-reduced-motion: reduce) {
  *,
  *::before,
  *::after {
    transition-duration: 0.01ms !important;
  }
}
</style>
