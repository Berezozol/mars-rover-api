import type { TargetedKeyboardEvent, TargetedPointerEvent } from "preact";
import type { StateUpdater } from "preact/hooks";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "preact/hooks";
import { api } from "../api/client";
import { describeError } from "../api/errors";
import type { Rover, Waypoint } from "../api/types";
import { ApiHint } from "../components/ApiHint";
import { BasemapCredit } from "../components/MapBits";
import { ZoomButtons } from "../components/ZoomButtons";
import {
  globalTileHref,
  loadGlobalBasemap,
  planGlobalWrapped,
  type GlobalBasemap,
  type WrappedTile,
} from "../lib/basemap";
import { globalTileImageBounds } from "../lib/globalGrid";
import { useMedia, useRovers } from "../lib/hooks";
import { landingOf, LANDING_SITES } from "../lib/landingSites";
import {
  clampPos,
  defaultPos,
  fmtLat,
  fmtLon,
  gridStep,
  kxAt,
  boxAround,
  labelWidth,
  layoutMarkers,
  marsQuery,
  MAX_PPD,
  minPpd,
  panBy,
  parseMarsQuery,
  placeLabel,
  ppdOfZ,
  screenX,
  screenY,
  stepDigits,
  toEast360,
  wrapLon,
  worldCopies,
  zOfPpd,
  zoomAround,
  type Box,
  type LabelSide,
  type MarsPos,
} from "../lib/marsView";
import { scaleBar, scaleLabel, type View } from "../lib/mapgeo";
import { useMapWheel } from "../lib/useMapWheel";
import { ZOOM_STEP } from "../lib/mapZoom";
import { Link, replaceKeepingState, useLocation } from "../router";
import "../mars.css";
import { pageText, useHead } from "../seo/head";

const ORDER = ["curiosity", "perseverance", "spirit", "opportunity"];
/** Preferred side of a marker for its name (another one is taken if it covers a marker or a label). */
const LABEL_SIDE: Record<string, LabelSide> = {
  curiosity: "t",
  perseverance: "t",
  spirit: "b",
  opportunity: "r",
};
const FALLBACK_SIDES: LabelSide[] = ["t", "b", "r", "l", "bs", "be"];
/** The planet imagery ends here; above it the map is empty (degrees north). */
const IMAGERY_NORTH = 87.3;
const NO_IMAGERY_TEXT = "No imagery north of 87°N";
/** Width of the coordinates plate until it is measured. */
const READOUT_WIDTH = 274;
/** Advance of one character of the 11 px monospace grid labels. */
const GRID_CHAR = 6.6;
/** Rovers whose own route map exists (the others have only the landing site here). */
const HAS_MAP = new Set(["curiosity", "perseverance"]);
const BASEMAP_KEY = "solindex.map.basemap";
const FALLBACK_SIZE = { W: 1000, H: 560 };
const KEY_STEP = 60;
const MARKER_MARGIN = 80;
/** Pixels per degree from which the view counts as close: route map link, "landing" by every pair. */
const NEAR_PPD = 25;

const FOCUS_ROVERS = ["curiosity", "perseverance"];

function readBasemapOn(): boolean {
  try {
    return window.localStorage.getItem(BASEMAP_KEY) !== "off";
  } catch {
    return true;
  }
}

function roverName(id: string, rovers: Rover[] | null): string {
  return rovers?.find((r) => r.id === id)?.name ?? id.charAt(0).toUpperCase() + id.slice(1);
}

const statusText = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

type Pos0 = Omit<MarsPos, "ppd"> & { ppd: number | null };

function posFromQuery(search: string): Pos0 | null {
  const q = parseMarsQuery(search);
  if (q.lat === undefined && q.lon === undefined && q.z === undefined) return null;
  return {
    lat: q.lat ?? 0,
    lon: q.lon ?? 100,
    // A scale below the limit of this window (the whole planet by width) is clamped to it.
    ppd: q.z === undefined ? null : ppdOfZ(q.z),
  };
}

interface CardState {
  id: string;
  kind: "cur" | "land";
}

export function Mars() {
  useHead({});
  const loc = useLocation();
  const phone = useMedia("(max-width: 640px)", false);
  const [rovers, reloadRovers] = useRovers();
  const roverList = rovers.status === "ok" ? rovers.data : null;

  // Last stops of the two rovers that have positions: undefined while loading, null when missing or failed.
  const [stops, setStops] = useState<Record<string, Waypoint | null | undefined>>({});
  useEffect(() => {
    const ctl = new AbortController();
    for (const id of FOCUS_ROVERS) {
      api
        .locationLatest(id, ctl.signal)
        .then((r) => (r.available ? (r.items[0] ?? null) : null))
        .catch(() => null)
        .then((w) => {
          if (!ctl.signal.aborted) setStops((s) => ({ ...s, [id]: w }));
        });
    }
    return () => ctl.abort();
  }, []);

  // The global layer: undefined while loading, null when it is not available.
  const [globalMap, setGlobalMap] = useState<GlobalBasemap | null | undefined>(undefined);
  useEffect(() => {
    const ctl = new AbortController();
    loadGlobalBasemap(ctl.signal).then((m) => {
      if (!ctl.signal.aborted) setGlobalMap(m);
    });
    return () => ctl.abort();
  }, []);
  const [basemapOn, setBasemapOnState] = useState(readBasemapOn);
  const setBasemapOn = (on: boolean) => {
    setBasemapOnState(on);
    try {
      if (on) window.localStorage.removeItem(BASEMAP_KEY);
      else window.localStorage.setItem(BASEMAP_KEY, "off");
    } catch {
      // storage unavailable: the choice lasts for this visit only
    }
  };
  const [broken, setBroken] = useState<ReadonlySet<string>>(() => new Set());
  const showBasemap = !!globalMap && basemapOn;

  // Size of the map.
  const mapRef = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState(FALLBACK_SIZE);
  useEffect(() => {
    const el = mapRef.current;
    if (!el) return;
    const measure = () => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        setSize((s) => (s.W === r.width && s.H === r.height ? s : { W: r.width, H: r.height }));
      }
    };
    measure();
    window.addEventListener("resize", measure);
    const ro = typeof ResizeObserver === "function" ? new ResizeObserver(measure) : null;
    ro?.observe(el);
    return () => {
      window.removeEventListener("resize", measure);
      ro?.disconnect();
    };
  }, []);
  const { W, H } = size;

  // The position: null is the default view of the window; the address may set it.
  const [pos0, setPos0] = useState<Pos0 | null>(() => posFromQuery(window.location.search));
  const lastWritten = useRef(window.location.search);
  const pos: MarsPos = useMemo(
    () =>
      clampPos(
        { ...(pos0 ?? defaultPos(W, phone)), ppd: pos0?.ppd ?? defaultPos(W, phone).ppd },
        W,
        H,
      ),
    [pos0, W, H, phone],
  );
  const posRef = useRef(pos);
  posRef.current = pos;
  const sizeRef = useRef(size);
  sizeRef.current = size;
  const setPos = (next: MarsPos | ((p: MarsPos) => MarsPos)) => {
    const { W: w, H: h } = sizeRef.current;
    const p = typeof next === "function" ? next(posRef.current) : next;
    const c = clampPos(p, w, h);
    posRef.current = c;
    setPos0(c);
  };

  // A link to /mars?... while the page is open (the header item, "Whole Mars"): take its view.
  // Depends on the whole location, new on every navigation: the address written below is not reported to the
  // router, so for it /mars after a pan is still the same (empty) query.
  useEffect(() => {
    if (loc.search === lastWritten.current) return;
    lastWritten.current = loc.search;
    setPos0(posFromQuery(loc.search));
  }, [loc]);

  // The address follows the view (replaceState, at most every 250 ms).
  useEffect(() => {
    if (!pos0) return;
    const t = window.setTimeout(() => {
      const z = zOfPpd(posRef.current.ppd);
      const q = marsQuery({ lat: posRef.current.lat, lon: posRef.current.lon, z });
      if (q === window.location.search) return;
      lastWritten.current = q;
      try {
        replaceKeepingState(`${window.location.pathname}${q}`);
      } catch {
        // some browsers limit how often the address may change
      }
    }, 250);
    return () => window.clearTimeout(t);
  }, [pos0]);

  // The wheel zooms an active map (and Ctrl/Cmd + wheel any map); a touch on the map makes it active.
  const wheelView = (u: StateUpdater<View>) =>
    setPos((p) => {
      const kx = kxAt(p.lat);
      const v: View = {
        W: sizeRef.current.W,
        H: sizeRef.current.H,
        ppu: p.ppd,
        cx: p.lon * kx,
        cy: -p.lat,
      };
      const n = typeof u === "function" ? u(v) : u;
      return { lat: -n.cy, lon: n.cx / kx, ppd: n.ppu };
    });
  const active = useMapWheel(mapRef, wheelView, () => minPpd(sizeRef.current.W), MAX_PPD);

  // ----- zoom limits, live announcement -----
  // 1%: a reloaded address keeps `z` to two digits only, which is up to 0.35% off the limit.
  const canOut = pos.ppd > minPpd(W) * 1.01;
  const canIn = pos.ppd < MAX_PPD * 0.999;
  const zoomBy = (f: number) => setPos((p) => zoomAround(p, f, W / 2, H / 2, W, H));

  const [live, setLive] = useState("");
  useEffect(() => {
    if (!pos0) return;
    const t = window.setTimeout(
      () => setLive(`View centre ${fmtLat(pos.lat)}, ${fmtLon(pos.lon)}`),
      500,
    );
    return () => window.clearTimeout(t);
  }, [pos0, pos.lat, pos.lon]);

  // ----- the card of a marker -----
  const [card, setCard] = useState<CardState | null>(null);
  const cardRef = useRef<HTMLElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const focusAfter = useRef<{ id: string; kind?: "cur" | "land" } | { cluster: string[] } | null>(
    null,
  );
  const focusMarker = (id: string, kind?: "cur" | "land"): boolean => {
    const sel = `.mars-mk[data-rover="${id}"]${kind ? `[data-kind="${kind}"]` : ""}`;
    const b = mapRef.current?.querySelector<HTMLElement>(sel);
    if (!b) return false;
    b.focus();
    return true;
  };
  const closeCard = () => {
    const c = card;
    setCard(null);
    if (c) focusAfter.current = { id: c.id, kind: c.kind };
  };

  // After opening: the focus goes to the card heading (Tab then reaches its links). On a wide screen the
  // view moves aside when the panel would cover the marker; on a phone the card is below the map.
  useEffect(() => {
    if (!card) return;
    headingRef.current?.focus({ preventScroll: true });
    if (phone) return;
    const map = mapRef.current;
    const panel = cardRef.current;
    const marker = map?.querySelector<HTMLElement>(
      `.mars-mk[data-rover="${card.id}"][data-kind="${card.kind}"]`,
    );
    if (!map || !panel || !marker) return;
    const m = map.getBoundingClientRect();
    const c = panel.getBoundingClientRect();
    const k = marker.getBoundingClientRect();
    if (m.width === 0 || c.width === 0 || c.height >= m.height * 0.9) return;
    const mx = k.left + k.width / 2 - m.left;
    const free = c.left - m.left;
    const tx = mx > free - 30 ? free / 2 : mx;
    if (tx !== mx) setPos((p) => panBy(p, tx - mx, 0, sizeRef.current.W, sizeRef.current.H));
  }, [card, phone]);

  // A layout effect runs with the commit that drew the new markers: a passive effect still pending from an
  // earlier render could take the request before that commit.
  useLayoutEffect(() => {
    const f = focusAfter.current;
    if (!f) return;
    focusAfter.current = null;
    if ("cluster" in f) {
      // After zooming into a cluster: one of its rovers, or the cluster that still holds them.
      const el = mapRef.current;
      const marker =
        f.cluster
          .map((id) => el?.querySelector<HTMLElement>(`.mars-mk[data-rover="${id}"]`))
          .find(Boolean) ??
        f.cluster
          .map((id) => el?.querySelector<HTMLElement>(`.mars-mk[data-cluster~="${id}"]`))
          .find(Boolean);
      (marker ?? el)?.focus({ preventScroll: true });
    } else if (!focusMarker(f.id, f.kind)) mapRef.current?.focus();
  });

  // ----- keyboard -----
  const onKeyDown = (e: TargetedKeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape" && card) {
      e.preventDefault();
      closeCard();
      return;
    }
    if (e.target !== e.currentTarget || e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === "ArrowLeft") setPos((p) => panBy(p, KEY_STEP, 0, W, H));
    else if (e.key === "ArrowRight") setPos((p) => panBy(p, -KEY_STEP, 0, W, H));
    else if (e.key === "ArrowUp") setPos((p) => panBy(p, 0, KEY_STEP, W, H));
    else if (e.key === "ArrowDown") setPos((p) => panBy(p, 0, -KEY_STEP, W, H));
    else if (e.key === "+" || e.key === "=") zoomBy(ZOOM_STEP);
    else if (e.key === "-" || e.key === "_") zoomBy(1 / ZOOM_STEP);
    else return;
    e.preventDefault();
  };

  // ----- pointers: one finger or the mouse pans, two fingers pinch -----
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const [dragging, setDragging] = useState(false);
  const rel = (e: { clientX: number; clientY: number }) => {
    const r = mapRef.current?.getBoundingClientRect();
    return { x: e.clientX - (r?.left ?? 0), y: e.clientY - (r?.top ?? 0) };
  };
  const onPointerDown = (e: TargetedPointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest(".mars-mk, .mars-zoom, .mars-card-panel, .mars-detail"))
      return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    if (pointers.current.size >= 2) return; // a third finger does not take part in the pinch
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // a pointer that is already gone
    }
    setDragging(true);
  };
  const onPointerMove = (e: TargetedPointerEvent<HTMLDivElement>) => {
    const prev = pointers.current.get(e.pointerId);
    if (!prev) return;
    const pts = pointers.current;
    if (pts.size >= 2) {
      const [a, b] = [...pts.values()] as [{ x: number; y: number }, { x: number; y: number }];
      const [pa, pb] = pts.get(e.pointerId) === a ? [a, b] : [b, a];
      const before = Math.hypot(a.x - b.x, a.y - b.y);
      const midBefore = rel({ clientX: (a.x + b.x) / 2, clientY: (a.y + b.y) / 2 });
      pa.x = e.clientX;
      pa.y = e.clientY;
      const after = Math.hypot(pa.x - pb.x, pa.y - pb.y);
      const midAfter = rel({ clientX: (pa.x + pb.x) / 2, clientY: (pa.y + pb.y) / 2 });
      if (before > 0 && after > 0) {
        setPos((p) =>
          panBy(
            zoomAround(p, after / before, midBefore.x, midBefore.y, W, H),
            midAfter.x - midBefore.x,
            midAfter.y - midBefore.y,
            W,
            H,
          ),
        );
      }
      return;
    }
    const dx = e.clientX - prev.x;
    const dy = e.clientY - prev.y;
    prev.x = e.clientX;
    prev.y = e.clientY;
    if (dx !== 0 || dy !== 0) setPos((p) => panBy(p, dx, dy, W, H));
  };
  const onPointerEnd = (e: TargetedPointerEvent<HTMLDivElement>) => {
    pointers.current.delete(e.pointerId);
    if (pointers.current.size === 0) setDragging(false);
  };

  // ----- derived drawing data -----
  const kx = kxAt(pos.lat);
  const east = toEast360(pos.lon);
  const dpr = typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1;
  const plan = useMemo(() => {
    if (!globalMap || !showBasemap) return null;
    const half = (W / 2 + 64) / (pos.ppd * kx);
    return planGlobalWrapped(
      globalMap,
      { W, H, ppu: pos.ppd, lat: pos.lat },
      east,
      kx,
      dpr,
      worldCopies(east - half, east + half),
    );
  }, [globalMap, showBasemap, W, H, pos.ppd, pos.lat, east, kx, dpr]);
  const close = pos.ppd >= NEAR_PPD;
  const layout = useMemo(() => {
    const input = [];
    for (const id of ORDER) {
      const site = landingOf(id);
      if (!site) continue;
      const cur = (FOCUS_ROVERS.includes(id) ? stops[id] : null) ?? null;
      for (const k of [-1, 0, 1]) {
        const land = { x: screenX(pos, W, site.lon, k), y: screenY(pos, H, site.lat) };
        const c = cur ? { x: screenX(pos, W, cur.lon, k), y: screenY(pos, H, cur.lat) } : undefined;
        const spots = c ? [land, c] : [land];
        if (spots.every((s) => s.x < -MARKER_MARGIN || s.x > W + MARKER_MARGIN)) continue;
        if (spots.every((s) => s.y < -MARKER_MARGIN || s.y > H + MARKER_MARGIN)) continue;
        input.push({ key: `${id}:${k}`, id, cur: c, land });
      }
    }
    return layoutMarkers(input);
  }, [pos, W, H, stops]);
  const inView = (x: number, y: number) => x >= 0 && x <= W && y >= 0 && y <= H;

  const scale = scaleBar(pos.ppd, Math.min(130, W / 3));
  const hintFor = useMemo(() => {
    if (pos.ppd < NEAR_PPD) return null;
    for (const id of ORDER.filter((r) => HAS_MAP.has(r))) {
      const p = stops[id] ?? landingOf(id);
      if (!p) continue;
      if (Math.abs(p.lat - pos.lat) < 1.5 && Math.abs(wrapLon(p.lon - pos.lon)) < 1.5 / kx)
        return id;
    }
    return null;
  }, [pos, kx, stops]);

  const credits = plan?.credits ?? [];

  // ----- the list under the map: show a rover on the map -----
  const showOnMap = (id: string) => {
    const site = landingOf(id);
    if (!site) return;
    const cur = stops[id];
    setCard(null);
    setPos((p) => ({
      lat: cur ? cur.lat : site.lat,
      lon: cur ? cur.lon : site.lon,
      ppd: Math.min(Math.max(p.ppd, 14), MAX_PPD),
    }));
    focusAfter.current = { id };
    mapRef.current?.scrollIntoView?.({ block: "nearest" });
  };

  // The real width of the coordinates plate: grid labels stop before it.
  const readoutRef = useRef<HTMLDivElement>(null);
  const [readoutW, setReadoutW] = useState(READOUT_WIDTH);
  useLayoutEffect(() => {
    const el = readoutRef.current;
    if (!el) return;
    const measure = () => {
      const w = el.getBoundingClientRect().width;
      if (w > 0 && w < W) setReadoutW(w);
    };
    measure();
    // Its text changes with the position; without ResizeObserver the first measure stays.
    if (typeof ResizeObserver !== "function") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [W]);

  // ----- drawing -----
  const lines = useMemo(() => {
    const ppx = pos.ppd * kx;
    const out: { key: string; x1: number; y1: number; x2: number; y2: number; cls?: string }[] = [];
    const labels: { key: string; x: number; y: number; text: string }[] = [];
    const sLon = gridStep(ppx, 96);
    const sLat = gridStep(pos.ppd, 80);
    const lonL = pos.lon - W / 2 / ppx;
    const lonR = pos.lon + W / 2 / ppx;
    const latT = pos.lat + H / 2 / pos.ppd;
    const latB = pos.lat - H / 2 / pos.ppd;
    const planetBottom = screenY(pos, H, -90);
    const ly = Math.min(H - 8, planetBottom - 8);
    const readoutLeft = W - 12 - readoutW;
    for (let i = Math.ceil(lonL / sLon); i * sLon <= lonR && i < 100000; i++) {
      const lon = i * sLon;
      const x = W / 2 + (lon - pos.lon) * ppx;
      out.push({ key: `lo${i}`, x1: x, y1: 0, x2: x, y2: H });
      const text = fmtLon(lon, stepDigits(sLon));
      if (!(ly > H - 40 && x + 4 + text.length * GRID_CHAR > readoutLeft - 4)) {
        labels.push({ key: `lol${i}`, x: x + 4, y: ly, text });
      }
    }
    const labelX = phone ? 6 : 66;
    for (
      let i = Math.ceil(Math.max(latB, -90) / sLat);
      i * sLat <= Math.min(latT, 90) && i < 100000;
      i++
    ) {
      const lat = i * sLat;
      const y = screenY(pos, H, lat);
      out.push({ key: `la${i}`, x1: 0, y1: y, x2: W, y2: y });
      if (Math.abs(lat) < 90) {
        labels.push({
          key: `lal${i}`,
          x: labelX,
          y: y - 4,
          text: lat === 0 ? "0°" : fmtLat(lat, stepDigits(sLat)),
        });
      }
    }
    for (const lat of [90, -90]) {
      const y = screenY(pos, H, lat);
      if (y > -1 && y < H + 1) {
        out.push({ key: `edge${lat}`, x1: 0, y1: y, x2: W, y2: y, cls: "mars-edge" });
        labels.push({
          key: `edget${lat}`,
          x: labelX,
          // The lower one stands clear of the row of meridian labels.
          y: lat > 0 ? y + 14 : y - 22,
          text: "Map edge",
        });
      }
    }
    return { out, labels };
  }, [pos, kx, W, H, phone, readoutW]);

  // Tiles are in the 0..360 frame of the grid: their x is measured from the centre as an east longitude.
  const tileX = (lon: number, k: number) => W / 2 + (lon + 360 * k - east) * pos.ppd * kx;
  const tileImg = (t: WrappedTile, layer: number) => {
    if (!globalMap) return null;
    const href = globalTileHref(globalMap, t.z, t.x, t.y);
    if (broken.has(href)) return null;
    const b = globalTileImageBounds(t.z, t.y, t.x, globalMap.grid);
    const x0 = tileX(b.west, t.k);
    const x1 = tileX(b.east, t.k);
    const y0 = screenY(pos, H, b.north);
    const y1 = screenY(pos, H, b.south);
    const r2 = (n: number) => Math.round(n * 100) / 100;
    return (
      <image
        key={`${layer}/${t.k}/${t.z}/${t.x}/${t.y}`}
        href={href}
        x={r2(x0)}
        y={r2(y0)}
        width={r2(x1 - x0 + 0.5)}
        height={r2(y1 - y0 + 0.5)}
        preserveAspectRatio="none"
        {...{ decoding: "async" }}
        onError={() => setBroken((s) => (s.has(href) ? s : new Set(s).add(href)))}
      />
    );
  };

  const markerButtons: preact.ComponentChildren[] = [];
  const labelEls: preact.ComponentChildren[] = [];
  const leaders: preact.ComponentChildren[] = [];
  const groups = layout.groups.filter((g) => !g.clustered);
  const clusters = layout.clusters.filter((c) => inView(c.x, c.y));
  // What labels must not cover: the zoom buttons, the markers (a foreign one with its whole hit area),
  // the true points of moved markers and the labels placed before.
  const zoomX = phone ? W - 56 : 12;
  const taken: (Box & { owner?: string })[] = [{ x0: zoomX, x1: zoomX + 44, y0: 12, y1: 106 }];
  for (const g of groups) {
    for (const m of g.cur ? [g.cur, g.land] : [g.land]) {
      if (!inView(m.x, m.y)) continue;
      taken.push({ ...boxAround(m.x, m.y, 44), owner: g.key });
      if (m.moved) taken.push(boxAround(m.tx, m.ty, 8));
    }
  }
  for (const c of clusters) taken.push({ ...boxAround(c.x, c.y, 44), owner: c.ids.join(",") });
  const addLabel = (
    key: string,
    owner: string,
    at: { x: number; y: number },
    text: string,
    sides: LabelSide[],
  ) => {
    // The own markers only hide what is under their glyphs.
    const avoid = taken.map((b) =>
      b.owner === owner ? boxAround((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2, 22) : b,
    );
    const { side, box } = placeLabel(at.x, at.y, labelWidth(text), sides, avoid, W, H);
    taken.push(box);
    labelEls.push(
      <span
        key={key}
        class={`mars-lab mars-lab-${side}`}
        style={{ left: `${at.x.toFixed(1)}px`, top: `${at.y.toFixed(1)}px` }}
        aria-hidden="true"
      >
        {text}
      </span>,
    );
  };

  for (const g of groups) {
    const name = roverName(g.id, roverList);
    for (const m of g.cur ? [g.cur, g.land] : [g.land]) {
      if (!inView(m.x, m.y)) continue;
      if (m.moved) {
        leaders.push(
          <g key={`lead:${g.key}:${m.kind}`}>
            <line class="mars-leader-halo" x1={m.tx} y1={m.ty} x2={m.x} y2={m.y} />
            <line class="mars-leader" x1={m.tx} y1={m.ty} x2={m.x} y2={m.y} />
            <circle class="mars-true" cx={m.tx} cy={m.ty} r="2.5" />
          </g>,
        );
      }
      const pressed = card?.id === g.id && card.kind === m.kind;
      markerButtons.push(
        <button
          key={`${g.key}:${m.kind}`}
          type="button"
          class={`mars-mk mars-mk-${m.kind}`}
          style={{ left: `${m.x.toFixed(1)}px`, top: `${m.y.toFixed(1)}px` }}
          data-rover={g.id}
          data-kind={m.kind}
          aria-label={`${name}, ${m.kind === "cur" ? "current position" : "landing site"}`}
          aria-haspopup="dialog"
          aria-expanded={pressed}
          onClick={() => setCard({ id: g.id, kind: m.kind })}
        >
          <span class="mars-mk-ico" />
        </button>,
      );
    }
  }
  // Names first, then the "landing" words of the pairs, which have more places to go.
  for (const g of groups) {
    const anchor = g.cur ?? g.land;
    if (!inView(anchor.x, anchor.y)) continue;
    const name = roverName(g.id, roverList);
    let side = LABEL_SIDE[g.id] ?? "r";
    if (phone && g.id === "opportunity") side = "b";
    // The name of a pair drawn apart goes away from its ring.
    if (g.cur?.moved) side = g.cur.y > g.land.y ? "b" : "t";
    const text = g.cur ? name : `${name} landing`;
    addLabel(`lab:${g.key}`, g.key, anchor, text, [side, ...FALLBACK_SIDES]);
  }
  for (const g of groups) {
    if (!g.cur || !(g.land.moved || close) || !inView(g.land.x, g.land.y)) continue;
    const [h, hBack]: LabelSide[] = g.land.x < g.cur.x ? ["l", "r"] : ["r", "l"];
    const [v, vBack]: LabelSide[] = g.land.y < g.cur.y ? ["t", "b"] : ["b", "t"];
    addLabel(`lab2:${g.key}`, g.key, g.land, "landing", [h!, v!, hBack!, vBack!]);
  }
  for (const c of clusters) {
    const names = c.ids.map((id) => roverName(id, roverList)).join(", ");
    const key = `${c.ids.join(",")}:${Math.round(c.x / 10)}`;
    addLabel(`lab:cluster:${key}`, c.ids.join(","), c, names, ["b", "bs", "be", "t", "r", "l"]);
    markerButtons.push(
      <button
        key={`cluster:${key}`}
        type="button"
        class="mars-mk mars-mk-cluster"
        style={{ left: `${c.x.toFixed(1)}px`, top: `${c.y.toFixed(1)}px` }}
        data-cluster={c.ids.join(" ")}
        aria-label={`${c.ids.length} rovers: ${names}. Zoom in`}
        onClick={() => {
          // Centre the cluster first: zooming around a point near the edge would push its rovers out of view.
          setPos((p) =>
            zoomAround(panBy(p, W / 2 - c.x, H / 2 - c.y, W, H), 2.5, W / 2, H / 2, W, H),
          );
          focusAfter.current = { cluster: c.ids };
        }}
      >
        <span class="mars-mk-ico">{c.ids.length}</span>
      </button>,
    );
  }

  // Above the last latitude with imagery the map is empty: say why, just over that edge but always
  // below the "Map edge" line and its label, and inside the frame, above the coordinates plate.
  const noImagery =
    showBasemap && pos.lat + H / 2 / pos.ppd > IMAGERY_NORTH
      ? {
          x: W / 2,
          y: Math.min(
            H - 46,
            Math.max(
              14,
              screenY(pos, H, IMAGERY_NORTH) - 6,
              screenY(pos, H, 90) > -1 ? screenY(pos, H, 90) + 30 : 0,
            ),
          ),
        }
      : null;

  // A grid label gives way to the markers, their names, "Map edge" and the note above.
  const gridBox = (l: { x: number; y: number; text: string }): Box => ({
    x0: l.x,
    x1: l.x + l.text.length * GRID_CHAR,
    y0: l.y - 9,
    y1: l.y + 3,
  });
  const edgeLabels = lines.labels.filter((l) => l.key.startsWith("edge"));
  const occupied: Box[] = [...taken, ...edgeLabels.map(gridBox)];
  if (noImagery) {
    const w = NO_IMAGERY_TEXT.length * GRID_CHAR;
    occupied.push(gridBox({ x: noImagery.x - w / 2, y: noImagery.y, text: NO_IMAGERY_TEXT }));
  }
  const gridLabels = lines.labels.filter((l) => {
    if (l.key.startsWith("edge")) return false;
    const a = gridBox(l);
    return !occupied.some((b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1);
  });

  const loading = globalMap === undefined;
  const hint = hintFor ? roverName(hintFor, roverList) : null;

  // "Whole planet" is always the lowest zoom; the default view of a phone is closer than that.
  const reset = () => {
    setCard(null);
    // ppd 0 is clamped to the limit of the window; on a phone the address then follows as after any move.
    setPos0(phone ? { lat: 0, lon: defaultPos(W, phone).lon, ppd: 0 } : null);
    lastWritten.current = "";
    try {
      replaceKeepingState(window.location.pathname);
    } catch {
      // see above
    }
  };

  const rows = ORDER.map((id) => {
    const rover = roverList?.find((r) => r.id === id);
    return { id, rover, site: landingOf(id) };
  });

  // On a wide screen the card is a panel over the map, on a phone it follows the map in the page.
  const markerCard = card && (
    <MarkerCard
      card={card}
      rover={rows.find((r) => r.id === card.id)?.rover}
      roversStatus={rovers.status}
      cardRef={cardRef}
      headingRef={headingRef}
      onClose={closeCard}
    />
  );

  return (
    <div class="mars-page">
      <div class="mars-head">
        <h1>Whole Mars</h1>
        <p class="muted">
          <span>{pageText("/mars").lead[0]}</span>{" "}
          <span>
            Pan the planet and select a marker. Curiosity and Perseverance have route maps.
          </span>
        </p>
      </div>

      {rovers.status === "error" && (
        <div class="alert alert-warn" role="status">
          <div>
            <div class="alert-title">Rover details unavailable</div>
            <p>
              Dates and counters could not be loaded ({describeError(rovers.error).message}).
              Landing sites and the map still work.
            </p>
            <button class="btn btn-sm" type="button" onClick={reloadRovers}>
              Try again
            </button>
          </div>
        </div>
      )}

      <section class="card mars-card" aria-labelledby="mars-map-h">
        <h2 id="mars-map-h" class="visually-hidden">
          Map of Mars
        </h2>
        <div class="mars-tools" role="group" aria-label="Map controls">
          <label class="mars-tgl">
            <input
              type="checkbox"
              checked={showBasemap}
              disabled={!globalMap}
              onChange={(e) => setBasemapOn(e.currentTarget.checked)}
            />
            <span>{globalMap === null ? "Basemap (unavailable)" : "Basemap"}</span>
          </label>
          <button class="btn mars-reset" type="button" onClick={reset}>
            Whole planet
          </button>
          <div class="mars-legend" role="group" aria-label="Legend">
            <span>
              <i class="mars-lg-cur" aria-hidden="true" />
              Current position (diamond)
            </span>
            <span>
              <i class="mars-lg-land" aria-hidden="true" />
              Landing site (ring)
            </span>
          </div>
        </div>

        <div
          ref={mapRef}
          class={`mars-map${active ? " is-active" : ""}${dragging ? " dragging" : ""}`}
          tabIndex={0}
          role="group"
          aria-roledescription="interactive map"
          aria-label="Map of Mars. Drag or use arrow keys to move, plus and minus to zoom, Tab to reach rover markers, Escape to close a marker card."
          aria-describedby="mars-live"
          aria-busy={loading}
          onKeyDown={onKeyDown}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerEnd}
          onPointerCancel={onPointerEnd}
        >
          <svg
            class="mars-svg"
            viewBox={`0 0 ${W} ${H}`}
            aria-hidden="true"
            focusable="false"
            data-testid="mars-svg"
          >
            {plan && (
              <g class="basemap" aria-hidden="true">
                {plan.mars.map((tiles, i) => (
                  <g key={`mars${i}`} data-layer="mars">
                    {tiles.map((t) => tileImg(t, i))}
                  </g>
                ))}
              </g>
            )}
            {showBasemap && (
              <g class="mars-grid-under">
                {lines.out.map((l) => (
                  <line key={l.key} x1={l.x1} y1={l.y1} x2={l.x2} y2={l.y2} />
                ))}
              </g>
            )}
            <g class={showBasemap ? "mars-grid on-imagery" : "mars-grid"}>
              {lines.out.map((l) => (
                <line key={l.key} class={l.cls} x1={l.x1} y1={l.y1} x2={l.x2} y2={l.y2} />
              ))}
              {edgeLabels.map((l) => (
                <text key={l.key} class="mars-gt" x={l.x} y={l.y}>
                  {l.text}
                </text>
              ))}
              {gridLabels.map((l) => (
                <text key={l.key} class="mars-gt" x={l.x} y={l.y} data-testid="grid-label">
                  {l.text}
                </text>
              ))}
              {noImagery && (
                <>
                  {/* a plate: no grid line runs through the note */}
                  <rect
                    class="mars-gt-plate"
                    x={noImagery.x - (NO_IMAGERY_TEXT.length * GRID_CHAR) / 2 - 4}
                    y={noImagery.y - 11}
                    width={NO_IMAGERY_TEXT.length * GRID_CHAR + 8}
                    height={15}
                    rx={2}
                  />
                  <text
                    class="mars-gt"
                    x={noImagery.x}
                    y={noImagery.y}
                    text-anchor="middle"
                    data-testid="no-imagery"
                  >
                    {NO_IMAGERY_TEXT}
                  </text>
                </>
              )}
            </g>
            {leaders}
          </svg>
          <div class="mars-markers">
            {labelEls}
            {markerButtons}
          </div>

          {!phone && markerCard}

          <ZoomButtons
            class="mars-zoom"
            canIn={canIn}
            canOut={canOut}
            onIn={() => zoomBy(ZOOM_STEP)}
            onOut={() => zoomBy(1 / ZOOM_STEP)}
            title={{
              in: "Zoom in: maximum",
              out: "Zoom out: the whole planet is already in view",
            }}
          />

          {globalMap === null && (
            <div class="mars-note" role="status">
              Imagery unavailable
            </div>
          )}
          {hint && (
            <div class="mars-detail">
              Detailed imagery on the route map.{" "}
              <Link href={`/rovers/${hintFor}/map`}>Open the {hint} route map</Link>
            </div>
          )}
          <div class="mars-readout" ref={readoutRef} aria-hidden="true" data-testid="coord-readout">
            <span>
              {fmtLat(pos.lat)} {fmtLon(pos.lon)}
            </span>
            <span class="mars-scale">
              <i style={{ width: `${scale.px.toFixed(0)}px` }} />
              <span>{scaleLabel(scale.km)}</span>
            </span>
          </div>
          {loading && (
            <div class="mars-load">
              <div class="mars-load-bg" />
              <p role="status">Loading the map&hellip;</p>
            </div>
          )}
        </div>

        {phone && markerCard}

        <p class="hint mars-hint">
          <span class="mars-hint-fine">Drag to pan; click the map, then scroll to zoom</span>
          <span class="mars-hint-touch">Tap the map, then drag; pinch to zoom</span>
        </p>

        <div class="mars-caption">
          {showBasemap && credits.length > 0 && <BasemapCredit credit={credits} />}
          {!showBasemap && globalMap && <span class="imagery">Basemap hidden</span>}
          <span id="mars-live" class="visually-hidden" aria-live="polite">
            {live}
          </span>
        </div>
      </section>

      <h2 class="mars-section-h" id="mars-list-h">
        Rovers
      </h2>
      <p class="muted mars-list-note">
        The same markers as a list, with a way to centre the map on each.
      </p>
      <section class="card" aria-labelledby="mars-list-h">
        <ul class="mars-rlist">
          {rovers.status === "loading"
            ? [1, 2, 3, 4].map((i) => (
                <li key={i} aria-hidden="true">
                  <div class="mars-sk" style={{ width: "60%" }} />
                  <div class="mars-sk" style={{ width: "85%" }} />
                  <div class="mars-sk" style={{ width: "40%" }} />
                </li>
              ))
            : rows.flatMap(({ id, rover, site }) => {
                const hasCur = FOCUS_ROVERS.includes(id) && !!stops[id];
                const name = roverName(id, roverList);
                const where = site?.site ?? "";
                const meta = rover
                  ? `${where} · landed ${rover.landing_date} · sol ${rover.max_sol ?? "—"}`
                  : where;
                const items = [
                  <li key={id}>
                    <div class="mars-rl-name" id={`mars-rl-${id}`}>
                      {name}
                      {rover && (
                        <span
                          class={`badge ${rover.status === "active" ? "badge-active" : "badge-complete"}`}
                        >
                          {statusText(rover.status)}
                        </span>
                      )}
                    </div>
                    <div class="mars-rl-meta">
                      {meta}
                      <br />
                      {hasCur ? "Current position and landing site" : "Landing site only"}
                    </div>
                    <div class="mars-rl-act">
                      <button
                        class="mars-rl-btn"
                        type="button"
                        aria-describedby={`mars-rl-${id}`}
                        onClick={() => showOnMap(id)}
                      >
                        Show on map
                      </button>
                      {HAS_MAP.has(id) && (
                        <Link
                          class="btn"
                          href={`/rovers/${id}/map`}
                          aria-describedby={`mars-rl-${id}`}
                        >
                          Route map
                        </Link>
                      )}
                    </div>
                  </li>,
                ];
                if (id === "perseverance") {
                  items.push(
                    <li key="ingenuity">
                      <div class="mars-rl-name" id="mars-rl-ingenuity">
                        Ingenuity
                      </div>
                      <div class="mars-rl-meta">with Perseverance, Jezero crater</div>
                      <div class="mars-rl-act">
                        <Link
                          class="btn"
                          href="/rovers/ingenuity/flights"
                          aria-describedby="mars-rl-ingenuity"
                        >
                          Flights
                        </Link>
                      </div>
                    </li>,
                  );
                }
                return items;
              })}
        </ul>
      </section>

      <ApiHint
        lines={[
          "GET /tiles/mars.json",
          "GET /api/v2/rovers",
          "GET /api/v2/rovers/curiosity/location?latest=true",
          "GET /api/v2/rovers/perseverance/location?latest=true",
        ]}
      />
    </div>
  );
}

function MarkerCard({
  card,
  rover,
  roversStatus,
  cardRef,
  headingRef,
  onClose,
}: {
  card: CardState;
  rover: Rover | undefined;
  roversStatus: "loading" | "ok" | "error";
  cardRef: { current: HTMLElement | null };
  headingRef: { current: HTMLHeadingElement | null };
  onClose: () => void;
}) {
  const id = card.id;
  const site = LANDING_SITES.find((s) => s.rover === id);
  const name = rover?.name ?? id.charAt(0).toUpperCase() + id.slice(1);
  const unavailable = (
    <span class="muted">{roversStatus === "loading" ? "Loading…" : "Unavailable"}</span>
  );
  const route = HAS_MAP.has(id);
  return (
    <section
      class="mars-card-panel"
      ref={cardRef}
      role="dialog"
      aria-modal="false"
      aria-labelledby="mars-card-title"
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }}
    >
      <div class="mars-card-top">
        <h2 id="mars-card-title" ref={headingRef} tabIndex={-1}>
          {name}
        </h2>
        {rover && (
          <span class={`badge ${rover.status === "active" ? "badge-active" : "badge-complete"}`}>
            {statusText(rover.status)}
          </span>
        )}
        <button class="mars-card-x" type="button" aria-label="Close" onClick={onClose}>
          &times;
        </button>
      </div>
      <dl>
        <dt>Landed</dt>
        <dd>{rover ? rover.landing_date : unavailable}</dd>
        <dt>Landing site</dt>
        <dd>{site?.site ?? "—"}</dd>
        <dt>Latest sol</dt>
        <dd>{rover ? (rover.max_sol ?? "—") : unavailable}</dd>
      </dl>
      <ul class="mars-links">
        {route && (
          <li>
            <Link class="btn btn-primary" href={`/rovers/${id}/map`}>
              Route map
            </Link>
          </li>
        )}
        <li>
          <Link class="btn" href={`/rovers/${id}`}>
            Photos
          </Link>
        </li>
        <li>
          <Link class="btn" href={`/rovers/${id}/timeline`}>
            Timeline
          </Link>
        </li>
        {id === "perseverance" && (
          <li>
            <Link class="btn" href="/rovers/ingenuity/flights">
              Ingenuity flights
            </Link>
          </li>
        )}
      </ul>
      {!route && <p class="mars-card-note">Landing site only</p>}
    </section>
  );
}
