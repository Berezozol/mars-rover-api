import { useEffect } from "preact/hooks";
import { RadiationSection } from "../components/DataRadiation";
import { SamplesSection } from "../components/DataSamples";
import { WeatherSection } from "../components/DataWeather";
import { type DataSet, Link, navigate, useHash } from "../router";
import { pageText, useHead } from "../seo/head";
import { PageLead } from "../components/PageLead";

export const DATASETS: {
  key: DataSet;
  name: string;
  rovers: string[];
  blurb: string;
}[] = [
  {
    key: "samples",
    name: "Rock samples",
    rovers: ["Perseverance"],
    blurb: "Sealed sample tubes: where each came from and where it is now.",
  },
  {
    key: "radiation",
    name: "Radiation",
    rovers: ["Curiosity"],
    blurb: "Daily absorbed dose rate at the surface, from the RAD instrument.",
  },
  {
    key: "weather",
    name: "Weather",
    rovers: ["Perseverance", "Curiosity"],
    blurb: "Daily air temperature, pressure, humidity and more, by sol.",
  },
];

const OLD_HASH = /^#(samples|radiation|weather)$/;

/** Overview: one card per dataset, linking to its page. Old `/data#radiation` links go to the new paths. */
export function Data() {
  useHead({});
  const text = pageText("/data");
  const { hash, visit } = useHash();
  useEffect(() => {
    const m = OLD_HASH.exec(hash || window.location.hash);
    if (m) navigate(`/data/${m[1]}`, { replace: true });
  }, [hash, visit]);
  return (
    <>
      <PageLead h1={text.h1} lead={text.lead} />
      <ul class="ds-cards" aria-label="Datasets">
        {DATASETS.map((d) => (
          <li key={d.key} class="card ds-card">
            <h2>
              <Link href={`/data/${d.key}`}>{d.name}</Link>
            </h2>
            <p class="ds-rovers">
              {d.rovers.map((r) => (
                <span key={r} class="badge no-dot">
                  {r}
                </span>
              ))}
            </p>
            <p>{d.blurb}</p>
            <Link class="btn btn-sm" href={`/data/${d.key}`}>
              Open {d.name.toLowerCase()}
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

/** One dataset on its own page. */
export function DataSetPage({ set }: { set: DataSet }) {
  const d = DATASETS.find((x) => x.key === set)!;
  useHead({});
  const text = pageText(`/data/${set}`);
  return (
    <>
      <nav class="crumbs" aria-label="Breadcrumb">
        <Link href="/data">Data</Link> <span aria-hidden="true">/</span>{" "}
        <span aria-current="page">{d.name}</span>
      </nav>
      <h1>{text.h1}</h1>
      <p class="ds-rovers">
        {d.rovers.map((r) => (
          <span key={r} class="badge no-dot">
            {r}
          </span>
        ))}
      </p>
      <PageLead lead={text.lead} />
      <div class="ds-body">
        {set === "samples" && <SamplesSection />}
        {set === "radiation" && <RadiationSection />}
        {set === "weather" && <WeatherSection />}
      </div>
    </>
  );
}
