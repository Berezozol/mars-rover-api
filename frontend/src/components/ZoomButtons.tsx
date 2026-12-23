import { useLayoutEffect, useRef } from "preact/hooks";

/**
 * "Zoom in" / "Zoom out" buttons of a map. A button that reaches its limit becomes `disabled`; if it had
 * the focus, the focus moves to the other button first (a disabled button would drop it to the page).
 */
export function ZoomButtons({
  canIn,
  canOut,
  onIn,
  onOut,
  class: cls = "map-zoom",
  title: titles,
}: {
  canIn: boolean;
  canOut: boolean;
  onIn: () => void;
  onOut: () => void;
  class?: string;
  /** Hints for the two limits (shown while the button is disabled). */
  title?: { in?: string; out?: string };
}) {
  const inRef = useRef<HTMLButtonElement>(null);
  const outRef = useRef<HTMLButtonElement>(null);

  // Which button had the focus. Browsers differ in what a button that becomes disabled does with it
  // (blur event or not), so the last focused one is remembered and a blur counts only while it is enabled.
  const had = useRef<"in" | "out" | null>(null);
  const track = (which: "in" | "out") => ({
    onFocus: () => {
      had.current = which;
    },
    onBlur: (e: FocusEvent) => {
      if (!(e.currentTarget as HTMLButtonElement).disabled) had.current = null;
    },
  });

  // Before the browser paints the disabled state: move the focus to the other button.
  useLayoutEffect(() => {
    const active = document.activeElement;
    const lost = (b: HTMLButtonElement | null) => active === b || active === document.body;
    if (!canIn && had.current === "in" && canOut && lost(inRef.current)) outRef.current?.focus();
    else if (!canOut && had.current === "out" && canIn && lost(outRef.current))
      inRef.current?.focus();
  }, [canIn, canOut]);

  return (
    <div class={cls} role="group" aria-label="Zoom">
      <button
        type="button"
        ref={inRef}
        aria-label="Zoom in"
        disabled={!canIn}
        title={!canIn ? titles?.in : undefined}
        onClick={onIn}
        {...track("in")}
      >
        +
      </button>
      <button
        type="button"
        ref={outRef}
        aria-label="Zoom out"
        disabled={!canOut}
        title={!canOut ? titles?.out : undefined}
        onClick={onOut}
        {...track("out")}
      >
        {"\u2212"}
      </button>
    </div>
  );
}
