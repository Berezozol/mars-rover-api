// Small pieces shared by both maps over the orbital basemap.

/** Credit of the imagery as plain text under the map (outside the SVG, not focusable): one label, one source per line. */
export function BasemapCredit({ credit }: { credit: string | readonly string[] }) {
  const lines = (typeof credit === "string" ? [credit] : [...credit])
    .map((c) => c.replace(/^Basemap:\s*/, ""))
    .filter((c) => c !== "");
  if (lines.length === 0) return null;
  return (
    <div class="basemap-credit" data-testid="basemap-credit">
      <span class="basemap-credit-label">Imagery:</span>
      <ul class="basemap-credit-list">
        {lines.map((c) => (
          <li key={c} data-testid="basemap-credit-line">
            {c}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Hover ring around a stop at SVG point `pt`; with the basemap it gets a two-polarity halo. */
export function HoverRing({ pt, basemap }: { pt: [number, number]; basemap: boolean }) {
  const cx = pt[0].toFixed(1);
  const cy = pt[1].toFixed(1);
  return (
    <>
      {basemap ? (
        <>
          <circle class="hover-ring-halo halo-light" cx={cx} cy={cy} r="8" />
          <circle class="hover-ring-halo halo-dark" cx={cx} cy={cy} r="8" />
        </>
      ) : (
        <circle class="halo" cx={cx} cy={cy} r="8" />
      )}
      <circle class="hover-ring" cx={cx} cy={cy} r="8" />
    </>
  );
}

/** Two-polarity edge (light outside, dark inside) so a line reads on any imagery in either theme. */
export function Halo({ cls, d }: { cls: string; d: string }) {
  return (
    <>
      <path class={`${cls} halo-light`} d={d} />
      <path class={`${cls} halo-dark`} d={d} />
    </>
  );
}
