// Landing sites of the four Mars rovers: a reference table (the API has no landing positions).
// Latitude is planetocentric, longitude is east-positive in -180..180 (the same as the API).
// Sources: docs/DATA-SOURCES.md, "Места посадки роверов" (docs/reports/2026-12-17-hirise-edge-landing.md).

export interface LandingSite {
  rover: string;
  /** Name of the place, as shown on the card. */
  site: string;
  lat: number;
  lon: number;
  /** Where the coordinates come from. */
  source: string;
}

export const LANDING_SITES: LandingSite[] = [
  {
    rover: "curiosity",
    site: "Bradbury Landing, Gale crater",
    lat: -4.5895,
    lon: 137.4417,
    source: "First stop of the position feed; matches the published Bradbury Landing",
  },
  {
    rover: "perseverance",
    site: "Octavia E. Butler Landing, Jezero crater",
    lat: 18.4446,
    lon: 77.4509,
    source: "First stop of the position feed; matches the published Octavia E. Butler Landing",
  },
  {
    rover: "spirit",
    site: "Columbia Memorial Station, Gusev crater",
    lat: -14.572,
    lon: 175.478,
    source: "NSSDCA, MER-A (2003-027A): Gusev crater, 14.572 S, 175.478 E",
  },
  {
    rover: "opportunity",
    site: "Challenger Memorial Station, Meridiani Planum",
    lat: -1.946,
    lon: -5.527,
    source: "NSSDCA, MER-B (2003-032A): 1.946 S, 354.473 E",
  },
];

export const landingOf = (rover: string): LandingSite | undefined =>
  LANDING_SITES.find((s) => s.rover === rover);
