/** The one collapsed "API" hint of a data screen: the requests the screen made, as copyable lines. */
export function ApiHint({ lines }: { lines: string[] }) {
  return (
    <details class="api-hint">
      <summary>API</summary>
      {lines.map((line, i) => (
        <p key={i}>
          <code>{line}</code>
        </p>
      ))}
    </details>
  );
}
