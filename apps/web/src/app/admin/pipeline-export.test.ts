import { describe, expect, it } from "vitest";

import { pipelineExportState } from "./pipeline-export-contract";

describe("pipeline export browser contract", () => {
  it("accepts a marker only with the real export summary", () => {
    expect(
      pipelineExportState(200, {
        fixtureMarker: "private-owned-fixture",
        export: {
          id: "export_pipeline_snapshot",
          exportType: "pipeline_snapshot",
          status: "ready",
          recordCount: 2
        },
        rows: []
      })
    ).toEqual({
      status: "allowed",
      fixtureMarker: "private-owned-fixture",
      exportId: "export_pipeline_snapshot",
      recordCount: 2
    });
  });

  it("keeps an ordinary entitlement denial distinct from transport failure", () => {
    expect(pipelineExportState(403, { error: "ACCESS_DENIED" })).toEqual({ status: "denied" });
    expect(pipelineExportState(200, { fixtureMarker: "marker" })).toEqual({ status: "unavailable" });
    expect(pipelineExportState(503, { error: "TARGET_UNAVAILABLE" })).toEqual({ status: "unavailable" });
  });
});
