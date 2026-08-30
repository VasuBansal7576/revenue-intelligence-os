export type PipelineExportRow = Readonly<{
  id: string;
  name: string;
}>;

export type PipelineExportState =
  | { readonly status: "idle" }
  | { readonly status: "loading" }
  | {
      readonly status: "allowed";
      readonly fixtureMarker: string;
      readonly exportId: string;
      readonly recordCount: number;
      readonly executionMode: "local_replay";
      readonly rows: readonly PipelineExportRow[];
    }
  | { readonly status: "denied" }
  | { readonly status: "unavailable" };

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function pipelineExportState(status: number, body: unknown): PipelineExportState {
  if (status === 403 && isRecord(body) && body["error"] === "ACCESS_DENIED") {
    return { status: "denied" };
  }
  if (status !== 200 || !isRecord(body) || !isRecord(body["export"])) {
    return { status: "unavailable" };
  }
  const fixtureMarker = body["fixtureMarker"];
  const exportId = body["export"]["id"];
  const exportType = body["export"]["exportType"];
  const exportStatus = body["export"]["status"];
  const recordCount = body["export"]["recordCount"];
  const executionMode = body["executionMode"];
  const rows = body["rows"];
  if (
    typeof fixtureMarker !== "string" ||
    fixtureMarker.length === 0 ||
    typeof exportId !== "string" ||
    exportType !== "pipeline_snapshot" ||
    exportStatus !== "ready" ||
    typeof recordCount !== "number" ||
    !Number.isInteger(recordCount) ||
    recordCount < 0 ||
    executionMode !== "local_replay" ||
    !Array.isArray(rows) ||
    rows.length !== recordCount
  ) {
    return { status: "unavailable" };
  }
  const parsedRows: PipelineExportRow[] = [];
  for (const row of rows) {
    if (
      !isRecord(row) ||
      typeof row["id"] !== "string" ||
      row["id"].length === 0 ||
      typeof row["name"] !== "string" ||
      row["name"].length === 0
    ) {
      return { status: "unavailable" };
    }
    parsedRows.push({ id: row["id"], name: row["name"] });
  }
  return {
    status: "allowed",
    fixtureMarker,
    exportId,
    recordCount,
    executionMode,
    rows: parsedRows
  };
}
