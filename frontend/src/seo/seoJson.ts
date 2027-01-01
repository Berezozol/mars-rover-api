// `dist/seo.json` (version 1), emitted by the Vite plugin like `routes.json`.
import { ROUTE_TABLE } from "../routeTable";
import { PAGES, PLACEHOLDERS, type PageEntry } from "./pages";

const MAX_BYTES = 256 * 1024;

/** Throws on a route without an entry, an unknown placeholder or a file above 256 KB. */
export function seoJson(pages: Record<string, PageEntry> = PAGES): string {
  for (const { template } of ROUTE_TABLE) {
    if (!pages[template]) throw new Error(`seo.json: no entry for the route ${template}`);
  }
  for (const [key, entry] of Object.entries(pages)) {
    const { rovers, sitemap } = entry;
    // `true` means every rover, which is wrong for a page that has only some.
    if (
      rovers &&
      sitemap !== false &&
      (sitemap === true || sitemap.some((r) => !rovers.includes(r)))
    )
      throw new Error(`seo.json: the sitemap of ${key} is not a subset of its rovers`);
    const texts = [
      entry.title,
      entry.description ?? "",
      entry.h1 ?? "",
      ...(entry.lead ?? []),
      ...(entry.links ?? []).flatMap((l) => [l.href, l.text]),
    ];
    for (const [, name] of texts.join("\n").matchAll(/\{([^{}]*)\}/g)) {
      if (!PLACEHOLDERS.includes(name!)) {
        throw new Error(`seo.json: unknown placeholder {${name}} in ${key}`);
      }
    }
  }
  const text = `${JSON.stringify({ version: 1, pages })}\n`;
  const bytes = new TextEncoder().encode(text).length;
  if (bytes > MAX_BYTES) throw new Error(`seo.json: ${bytes} bytes, the limit is ${MAX_BYTES}`);
  return text;
}
