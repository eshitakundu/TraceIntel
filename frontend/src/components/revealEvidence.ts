/** Opens every capped list and <details> around an evidence item before the link jumps. */
export function revealEvidence(id: string) {
  const target = document.getElementById("evidence-" + id);
  if (!target) return;
  for (
    let list = target.closest(".capped");
    list;
    list = list.parentElement?.closest(".capped") ?? null
  )
    list.dispatchEvent(new Event("reveal"));
  for (
    let details = target.closest("details");
    details;
    details = details.parentElement?.closest("details") ?? null
  )
    details.open = true;
}
