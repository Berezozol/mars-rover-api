import {
  globalTileHref,
  tileBounds,
  tileHref,
  type Basemap,
  type BasemapPlan,
  type GlobalBasemap,
  type TileRef,
} from "../lib/basemap";
import { globalTileImageBounds } from "../lib/globalGrid";
import { project, type View } from "../lib/mapgeo";

const r2 = (n: number) => Math.round(n * 100) / 100;

/**
 * Orbital tiles as `<image>` elements; first child of the map SVG. Decorative (`aria-hidden`).
 * The planet-wide layer `mars` is drawn first, the rover's own layer over it.
 */
export function BasemapLayer({
  plan,
  basemap,
  globalMap = null,
  view,
  kx,
  broken,
  onBroken,
}: {
  /** Tiles to draw, from `planBasemap` (computed once by the caller, also used for the credit). */
  plan: BasemapPlan;
  basemap: Basemap | null;
  globalMap?: GlobalBasemap | null;
  view: View;
  kx: number;
  /** Hrefs that failed to load in this session: not drawn and not requested again. */
  broken: ReadonlySet<string>;
  onBroken: (href: string) => void;
}) {
  // Per layer two sublayers: two levels coarser underneath (no holes while the fine tiles load), then the chosen one.
  const draw = (
    layer: string,
    tiles: TileRef[],
    href: (t: TileRef) => string,
    bounds: (t: TileRef) => { west: number; east: number; north: number; south: number },
  ) =>
    tiles.map((t) => {
      const h = href(t);
      if (broken.has(h)) return null;
      const b = bounds(t);
      const [x0, y0] = project(view, kx, b.west, b.north);
      const [x1, y1] = project(view, kx, b.east, b.south);
      return (
        <image
          key={`${layer}/${t.z}/${t.x}/${t.y}`}
          href={h}
          x={r2(x0)}
          y={r2(y0)}
          width={r2(x1 - x0 + 0.5)}
          height={r2(y1 - y0 + 0.5)}
          preserveAspectRatio="none"
          {...{ decoding: "async" }}
          onError={() => onBroken(h)}
        />
      );
    });
  return (
    <g class="basemap" aria-hidden="true">
      {globalMap &&
        plan.mars.map((tiles, i) => (
          <g key={`mars${i}`} data-layer="mars">
            {draw(
              "mars",
              tiles,
              (t) => globalTileHref(globalMap, t.z, t.x, t.y),
              (t) => globalTileImageBounds(t.z, t.y, t.x, globalMap.grid),
            )}
          </g>
        ))}
      {basemap && plan.rover.length > 0 && (
        <g data-testid="detail-layer">
          {plan.rover.map((tiles, i) => (
            <g key={`rover${i}`}>
              {draw(
                "rover",
                tiles,
                (t) => tileHref(basemap, t.z, t.x, t.y),
                (t) => tileBounds(basemap, t.z, t.x, t.y),
              )}
            </g>
          ))}
        </g>
      )}
    </g>
  );
}
