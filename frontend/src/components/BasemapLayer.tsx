import { levelOf, tileBounds, tileHref, visibleTiles, type Basemap } from "../lib/basemap";
import { project, type View } from "../lib/mapgeo";

const r2 = (n: number) => Math.round(n * 100) / 100;

/** Orbital tiles as `<image>` elements; first child of the map SVG. Decorative (`aria-hidden`). */
export function BasemapLayer({
  basemap,
  z,
  view,
  kx,
  broken,
  onBroken,
}: {
  basemap: Basemap;
  z: number;
  view: View;
  kx: number;
  /** Hrefs that failed to load in this session: not drawn and not requested again. */
  broken: ReadonlySet<string>;
  onBroken: (href: string) => void;
}) {
  // Two sublayers: two levels coarser underneath (no holes while the fine tiles load), then `z`.
  const under = levelOf(basemap, z - 2) ? z - 2 : null;
  const zs = under === null ? [z] : [under, z];
  return (
    <g class="basemap" aria-hidden="true">
      {zs.map((lz) => (
        <g key={lz}>
          {visibleTiles(basemap, lz, view, kx).map((t) => {
            const href = tileHref(basemap, t.z, t.x, t.y);
            if (broken.has(href)) return null;
            const b = tileBounds(basemap, t.z, t.x, t.y);
            const [x0, y0] = project(view, kx, b.west, b.north);
            const [x1, y1] = project(view, kx, b.east, b.south);
            return (
              <image
                key={`${t.z}/${t.x}/${t.y}`}
                href={href}
                x={r2(x0)}
                y={r2(y0)}
                width={r2(x1 - x0 + 0.5)}
                height={r2(y1 - y0 + 0.5)}
                preserveAspectRatio="none"
                {...{ decoding: "async" }}
                onError={() => onBroken(href)}
              />
            );
          })}
        </g>
      ))}
    </g>
  );
}
