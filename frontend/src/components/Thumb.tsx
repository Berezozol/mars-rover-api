import { useState } from "preact/hooks";

interface Props {
  /** Candidate URLs in fallback order (small -> medium -> full). */
  sources: string[];
  alt: string;
  /** Load at once (first-screen tiles); the default is lazy. */
  eager?: boolean;
}

/**
 * A 4:3 box (CSS aspect-ratio, so the grid never jumps) with a lazy image shown whole: letterboxed
 * on a neutral background, never cropped or stretched. If an image fails to load, the next
 * candidate is tried.
 */
export function Thumb({ sources, alt, eager }: Props) {
  // The failure count belongs to one list of sources: a different list starts again at the first.
  const key = sources.join("|");
  const [failed, setFailed] = useState({ key, n: 0 });
  const i = failed.key === key ? failed.n : 0;
  const src = sources[i];
  return (
    <div class="thumb">
      {src ? (
        <img
          src={src}
          alt={alt}
          width={320}
          height={240}
          loading={eager ? "eager" : "lazy"}
          decoding="async"
          onError={() => setFailed({ key, n: i + 1 })}
        />
      ) : (
        <span class="thumb-fail" role="img" aria-label={`${alt} (preview unavailable)`}>
          Preview unavailable
        </span>
      )}
    </div>
  );
}
