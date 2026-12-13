// Orbital basemap state shared by both maps: the layer description, the on/off choice
// (remembered across visits and across both maps) and the tiles that failed to load.
import { useCallback, useEffect, useState } from "preact/hooks";
import { loadBasemap, type Basemap } from "./basemap";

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
  basemapOn: boolean;
  /** Description loaded and the toggle on. */
  showBasemap: boolean;
  /** Changes the toggle and remembers the choice. */
  setBasemapOn: (on: boolean) => void;
  brokenTiles: ReadonlySet<string>;
  onBrokenTile: (href: string) => void;
}

/** Loads the description after the map is on screen; any failure leaves the plain map. */
export function useBasemap(roverId: string): UseBasemap {
  const [basemap, setBasemap] = useState<Basemap | null>(null);
  const [basemapOn, setOn] = useState(readBasemapOn);
  const [brokenTiles, setBrokenTiles] = useState<ReadonlySet<string>>(() => new Set());
  useEffect(() => {
    const ctl = new AbortController();
    loadBasemap(roverId, ctl.signal).then((m) => {
      if (!ctl.signal.aborted) setBasemap(m);
    });
    return () => ctl.abort();
  }, [roverId]);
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
    basemapOn,
    showBasemap: basemap !== null && basemapOn,
    setBasemapOn,
    brokenTiles,
    onBrokenTile,
  };
}
