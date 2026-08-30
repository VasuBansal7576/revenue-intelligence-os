"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

import { dealDetailHref } from "../deal-navigation";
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
          <p>
            Check whether the current synthetic lifecycle state permits this staging export. Local replay does not prove
            payment-provider behavior.
          </p>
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
          {state.status === "denied" ? <span>Access denied by the staging entitlement rule.</span> : null}
          {state.status === "unavailable" ? <span>Export unavailable. Try again after checking the service.</span> : null}
          {state.status === "allowed" ? (
            <>
              <strong>Synthetic local replay</strong>
              <span>
                {state.recordCount} deal rows ready from {state.exportId}.
              </span>
              <ul className="pipeline-export-rows">
                {state.rows.map((row) => {
                  const href = dealDetailHref(row.id);
                  return (
                    <li key={row.id}>
                      {href ? <Link href={href}>{row.name}</Link> : <span>{row.name}</span>}
                      <code>{row.id}</code>
                    </li>
                  );
                })}
              </ul>
              <pre aria-label="Private fixture marker">{state.fixtureMarker}</pre>
            </>
          ) : null}
        </div>
      </div>
    </section>
  );
}
