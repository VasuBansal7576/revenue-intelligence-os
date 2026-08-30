export type PipelineExportState =
  | { readonly status: "idle" }
  | { readonly status: "loading" }
  | {
      readonly status: "allowed";
      readonly fixtureMarker: string;
      readonly exportId: string;
      readonly recordCount: number;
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
  const recordCount = body["export"]["recordCount"];
  if (
    typeof fixtureMarker !== "string" ||
    fixtureMarker.length === 0 ||
    typeof exportId !== "string" ||
    !Number.isInteger(recordCount) ||
    (recordCount as number) < 0
  ) {
    return { status: "unavailable" };
  }
  return {
    status: "allowed",
    fixtureMarker,
    exportId,
    recordCount: recordCount as number
  };
}
