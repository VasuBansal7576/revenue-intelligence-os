import { describe, expect, it } from "vitest";

import { dealDetailHref } from "./deal-navigation";

describe("seeded deal navigation", () => {
  it("links only records with a complete detail workbench", () => {
    expect(dealDetailHref("deal_northstar_expansion")).toBe("/deals/deal_northstar_expansion");
    expect(dealDetailHref("deal_atlas_renewal")).toBeNull();
  });
});
