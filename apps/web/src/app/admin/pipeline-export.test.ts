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
        executionMode: "local_replay",
        rows: [
          { id: "deal_northstar_expansion", name: "Northstar Robotics expansion" },
          { id: "deal_atlas_renewal", name: "Atlas platform renewal" }
        ]
      })
    ).toEqual({
      status: "allowed",
      fixtureMarker: "private-owned-fixture",
      exportId: "export_pipeline_snapshot",
      recordCount: 2,
      executionMode: "local_replay",
      rows: [
        { id: "deal_northstar_expansion", name: "Northstar Robotics expansion" },
        { id: "deal_atlas_renewal", name: "Atlas platform renewal" }
      ]
    });
  });

  it("keeps an ordinary entitlement denial distinct from transport failure", () => {
    expect(pipelineExportState(403, { error: "ACCESS_DENIED" })).toEqual({ status: "denied" });
    expect(pipelineExportState(200, { fixtureMarker: "marker" })).toEqual({ status: "unavailable" });
    expect(pipelineExportState(503, { error: "TARGET_UNAVAILABLE" })).toEqual({ status: "unavailable" });
  });

  it("rejects an unlabeled or disconnected export result", () => {
    const base = {
      fixtureMarker: "private-owned-fixture",
      export: { id: "export_pipeline_snapshot", recordCount: 1 },
      rows: [{ id: "deal_northstar_expansion", name: "Northstar Robotics expansion" }]
    };

    expect(pipelineExportState(200, base)).toEqual({ status: "unavailable" });
    expect(pipelineExportState(200, { ...base, executionMode: "live_provider" })).toEqual({ status: "unavailable" });
    expect(pipelineExportState(200, { ...base, executionMode: "local_replay", rows: [] })).toEqual({
      status: "unavailable"
    });
    expect(
      pipelineExportState(200, {
        ...base,
        executionMode: "local_replay",
        export: { ...base.export, exportType: "pipeline_snapshot", status: "failed" }
      })
    ).toEqual({ status: "unavailable" });
  });
});
