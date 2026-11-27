/**
 * The lab's section ids after moving one section a place up (-1) or down (+1), for
 * PUT /api/labs/{id}/sections/order. ids must be every section of the lab in the current order,
 * archived ones too. At either end, or for an unknown id, the order is unchanged.
 */
export function movedOrder(ids: number[], sectionId: number, direction: -1 | 1): number[] {
  const order = [...ids];
  const from = order.indexOf(sectionId);
  const to = from + direction;
  if (from < 0 || to < 0 || to >= order.length) return order;
  [order[from], order[to]] = [order[to], order[from]];
  return order;
}
