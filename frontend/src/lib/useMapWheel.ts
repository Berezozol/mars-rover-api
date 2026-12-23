// Active map and wheel zoom shared by both maps. A map becomes active after a click/tap or keyboard
// focus and inactive after a click outside or blur. Ctrl/Cmd + wheel always zooms; a plain wheel
// zooms only on an active map and otherwise scrolls the page.
import type { RefObject } from "preact";
import type { StateUpdater } from "preact/hooks";
import { useEffect, useRef, useState } from "preact/hooks";
import { MAX_PPU, zoomAt, type View } from "./mapgeo";

export function useMapWheel(
  mapRef: RefObject<HTMLElement | null>,
  setView: (u: StateUpdater<View>) => void,
  lowZoom: (v: View) => number,
  highZoom = MAX_PPU,
): boolean {
  const [active, setActive] = useState(false);
  const activeRef = useRef(false);
  activeRef.current = active;
  const lowRef = useRef(lowZoom);
  lowRef.current = lowZoom;

  useEffect(() => {
    const el = mapRef.current;
    if (!el) return;
    const on = () => setActive(true);
    // Focus counts only after a keyboard event (Tab, or Enter on a button), not after a mouse click elsewhere.
    let keyboard = false;
    const onKey = () => (keyboard = true);
    const onPointer = () => (keyboard = false);
    const onFocus = () => {
      if (keyboard) setActive(true);
    };
    const off = (e: Event) => {
      if (!el.contains(e.target as Node | null)) setActive(false);
    };
    const blur = (e: FocusEvent) => {
      if (!el.contains(e.relatedTarget as Node | null)) setActive(false);
    };
    el.addEventListener("pointerdown", on);
    el.addEventListener("focusin", onFocus);
    el.addEventListener("focusout", blur);
    document.addEventListener("pointerdown", off);
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onPointer, true);
    return () => {
      el.removeEventListener("pointerdown", on);
      el.removeEventListener("focusin", onFocus);
      el.removeEventListener("focusout", blur);
      document.removeEventListener("pointerdown", off);
      document.removeEventListener("keydown", onKey, true);
      document.removeEventListener("pointerdown", onPointer, true);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Needs a non-passive listener to be allowed to cancel the page scroll.
  useEffect(() => {
    const el = mapRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!(e.ctrlKey || e.metaKey || activeRef.current)) return;
      if (e.deltaY === 0) return;
      // A panel over the map scrolls its own content.
      if (e.target instanceof Element && e.target.closest("[data-own-wheel]")) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      // Normalise to px (line x16, page x map height); the step follows the magnitude.
      const dy = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? r.height : 1);
      const f = Math.min(2, Math.max(0.5, Math.exp(-dy * 0.002)));
      setView((v) =>
        zoomAt(v, f, e.clientX - r.left, e.clientY - r.top, lowRef.current(v), highZoom),
      );
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return active;
}
