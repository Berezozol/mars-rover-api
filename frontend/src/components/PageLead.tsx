/** The heading and lead that a robot gets in the HTML; either may be left to the page itself. */
export function PageLead({
  h1,
  lead,
  class: cls = "muted lead",
}: {
  h1?: string | null;
  lead?: string[] | null;
  class?: string;
}) {
  return (
    <>
      {h1 && <h1>{h1}</h1>}
      {lead?.map((text) => (
        <p key={text} class={cls}>
          {text}
        </p>
      ))}
    </>
  );
}
