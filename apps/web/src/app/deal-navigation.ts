const SEEDED_DEAL_WORKBENCHES = new Set(["deal_northstar_expansion"]);

export function dealDetailHref(dealId: string): string | null {
  return SEEDED_DEAL_WORKBENCHES.has(dealId) ? `/deals/${encodeURIComponent(dealId)}` : null;
}
