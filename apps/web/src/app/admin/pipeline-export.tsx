"use client";

import { useEffect, useState } from "react";

import { pipelineExportState, type PipelineExportState } from "./pipeline-export-contract";

export function PipelineExport() {
  const [state, setState] = useState<PipelineExportState>({ status: "idle" });
  const [ready, setReady] = useState(false);

  useEffect(() => setReady(true), []);

  async function exportPipeline() {
    setState({ status: "loading" });
    try {
      const response = await fetch("/api/export", {
        method: "GET",
        cache: "no-store",
        credentials: "same-origin"
      });
      let body: unknown;
      try {
        body = await response.json();
      } catch {
        setState({ status: "unavailable" });
        return;
      }
      setState(pipelineExportState(response.status, body));
    } catch {
      setState({ status: "unavailable" });
    }
  }

  return (
    <section className="panel pipeline-export-panel" aria-labelledby="pipeline-export-title">
      <div className="panel-header">
        <p>protected feature</p>
        <h2 id="pipeline-export-title">Pipeline snapshot export</h2>
      </div>
      <div className="panel-body pipeline-export-body">
        <div>
          <p>Download the current deal pipeline only when the active account has a confirmed paid subscription.</p>
          <button
            data-testid="pipeline-export-button"
            disabled={!ready || state.status === "loading"}
            onClick={exportPipeline}
            type="button"
          >
            {!ready ? "Loading export control…" : state.status === "loading" ? "Preparing export…" : "Export pipeline"}
          </button>
        </div>
        <div
          className={`pipeline-export-result pipeline-export-result-${state.status}`}
          data-status={state.status}
          data-testid="pipeline-export-result"
          role="status"
        >
          {state.status === "idle" ? <span>No export requested.</span> : null}
          {state.status === "loading" ? <span>Reading current entitlement…</span> : null}
          {state.status === "denied" ? <span>Access denied. A paid plan is required.</span> : null}
          {state.status === "unavailable" ? <span>Export unavailable. Try again after checking the service.</span> : null}
          {state.status === "allowed" ? (
            <>
              <span>{state.recordCount} deal rows ready from {state.exportId}.</span>
              <pre>{state.fixtureMarker}</pre>
            </>
          ) : null}
        </div>
      </div>
    </section>
  );
}
