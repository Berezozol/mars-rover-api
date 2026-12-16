// Orbital basemap state shared by both maps: the layer description, the on/off choice
// (remembered across visits and across both maps) and the tiles that failed to load.
import { useCallback, useEffect, useState } from "preact/hooks";
import { loadBasemap, loadGlobalBasemap, type Basemap, type GlobalBasemap } from "./basemap";

const BASEMAP_KEY = "solindex.map.basemap";

function readBasemapOn(): boolean {
  try {
    return window.localStorage.getItem(BASEMAP_KEY) !== "off";
  } catch {
    return true;
  }
}

export interface UseBasemap {
  /** The layer description; null while loading and when the rover has none (then the map stays plain). */
  basemap: Basemap | null;
  /** The planet-wide layer `mars` under it; null while loading and when it is not published. */
  globalMap: GlobalBasemap | null;
  /** At least one of the two layers loaded: the "Basemap" toggle is shown. */
  hasBasemap: boolean;
  basemapOn: boolean;
  /** A description loaded and the toggle on. */
  showBasemap: boolean;
  /** Changes the toggle and remembers the choice. */
  setBasemapOn: (on: boolean) => void;
  brokenTiles: ReadonlySet<string>;
  onBrokenTile: (href: string) => void;
}

/** Loads the description after the map is on screen; any failure leaves the plain map. */
export function useBasemap(roverId: string): UseBasemap {
  const [basemap, setBasemap] = useState<Basemap | null>(null);
  const [globalMap, setGlobalMap] = useState<GlobalBasemap | null>(null);
  const [basemapOn, setOn] = useState(readBasemapOn);
  const [brokenTiles, setBrokenTiles] = useState<ReadonlySet<string>>(() => new Set());
  useEffect(() => {
    const ctl = new AbortController();
    loadBasemap(roverId, ctl.signal).then((m) => {
      if (!ctl.signal.aborted) setBasemap(m);
    });
    return () => ctl.abort();
  }, [roverId]);
  // Requested once per page, in parallel with the rover layer; any failure leaves it out.
  useEffect(() => {
    const ctl = new AbortController();
    loadGlobalBasemap(ctl.signal).then((m) => {
      if (!ctl.signal.aborted) setGlobalMap(m);
    });
    return () => ctl.abort();
  }, []);
  const setBasemapOn = useCallback((on: boolean) => {
    setOn(on);
    try {
      if (on) window.localStorage.removeItem(BASEMAP_KEY);
      else window.localStorage.setItem(BASEMAP_KEY, "off");
    } catch {
      // storage unavailable: the choice lasts for this visit only
    }
  }, []);
  const onBrokenTile = useCallback(
    (href: string) => setBrokenTiles((s) => (s.has(href) ? s : new Set(s).add(href))),
    [],
  );
  return {
    basemap,
    globalMap,
    hasBasemap: basemap !== null || globalMap !== null,
    basemapOn,
    showBasemap: (basemap !== null || globalMap !== null) && basemapOn,
    setBasemapOn,
    brokenTiles,
    onBrokenTile,
  };
}
