<script>
  import { onMount } from "svelte";
  import { Action, api, apiAllPages, downloadReport, Status } from "@utsu/portal";
  import SapApplicationCard from "../components/SapApplicationCard.svelte";
  import { defaultWeights } from "@utsu/portal";

  const load = new Action(), loadWeights = new Action(), saveWeights = new Action(), exporting = new Action();
  const historyFile = new Action(), historyPreviewAction = new Action(), historyImport = new Action();
  const historyLoad = new Action();
  let weights = $state(""), page = $state(null), report = $state([]), cursor = $state("");
  let weightsConfigured = $state(null);
  let historyCsv = $state(""), historyPreview = $state(null), historyResults = $state({}), historyDetails = $state({});

  const refresh = async () => {
    page = await api("/admin/sap/applications?limit=100&cursor=" + encodeURIComponent(cursor));
    report = await apiAllPages("/admin/sap/review-report");
  };
  const reload = () => load.run(refresh);
  const fetchWeights = () => loadWeights.run(async () => {
    try {
      const config = await api("/admin/sap/weights");
      if (typeof config?.csv !== "string" || !config.csv) throw new Error("The saved weights response is invalid.");
      weights = config.csv;
      weightsConfigured = true;
    } catch (error) {
      if (error.status !== 404) throw error;
      weights = defaultWeights;
      weightsConfigured = false;
    }
  });
  onMount(() => { reload(); fetchWeights(); });

  const save = () => saveWeights.run(async () => {
    const result = await api("/admin/sap/weights", { method: "PUT", body: { csv: weights } });
    weightsConfigured = true;
    saveWeights.ok = `Weights saved (SHA-256: ${result.hash}). Reload applications to see updated scores.`;
  });

  const readHistoryFile = event => {
    const file = event.currentTarget.files?.[0];
    historyCsv = "";
    historyPreview = null;
    historyResults = {};
    historyDetails = {};
    if (!file) return;
    historyFile.run(async () => {
      if (file.size > 1000000) throw new Error("The CSV must be no larger than 1 MB.");
      historyCsv = await file.text();
      if (!historyCsv) throw new Error("The CSV is empty.");
    });
  };
  const previewHistory = () => historyPreviewAction.run(async () => {
    historyPreview = await api("/admin/sap/history/preview", { method: "POST", body: { csv: historyCsv } });
  });
  const importHistoryRow = item => historyImport.run(async () => {
    if (!confirm(`Import row ${item.line} for ${item.candidate_email || item.candidate_uuid}? Verify the account and source first.`)) return;
    const result = await api("/admin/sap/history/commit", { method: "POST", body: {
      csv: historyCsv, line: item.line, digest: item.digest, candidate_uuid: item.candidate_uuid,
      revision: item.revision, confirm: true
    } });
    historyResults = { ...historyResults, [item.digest]: result.status };
    historyPreview = await api("/admin/sap/history/preview", { method: "POST", body: { csv: historyCsv } });
  });
  const viewAccountHistory = uid => historyLoad.run(async () => {
    const records = await api(`/admin/sap/applications/${encodeURIComponent(uid)}/history`);
    historyDetails = { ...historyDetails, [uid]: records };
  });
</script>

<div class="card">
  <h2>SABP administration (experimental)</h2>
  <p>Review statements manually for all identifying information before confirming redaction.</p>
  <button class="secondary" onclick={() => exporting.run(() => downloadReport("/admin/sap/applications.csv", "sap-applications.csv"))}>
    Download applications CSV
  </button>
  <Status action={exporting} />
</div>
<div class="card">
  <h3>Historical application migration</h3>
  <p>Use a combined CSV with explicit decisions. Verify every account independently; historical payments are notes, not new payouts.</p>
  <label for="sap-history-csv">Historical applications CSV</label>
  <input id="sap-history-csv" type="file" accept=".csv,text/csv" onchange={readHistoryFile}
    disabled={historyFile.busy || historyPreviewAction.busy || historyImport.busy} />
  <Status action={historyFile} />
  <button class="secondary" onclick={previewHistory}
    disabled={!historyCsv || historyFile.busy || historyPreviewAction.busy || historyImport.busy}>Preview historical applications</button>
  <Status action={historyPreviewAction} />
  <Status action={historyImport} />
  <Status action={historyLoad} />
  {#if historyPreview}
    {#if !historyPreview.import_available}
      <p>Import is unavailable because this storage backend does not guarantee atomic creation.</p>
    {/if}
    <ul>
      {#each historyPreview.items as item (item.line)}
        <li>
          <p>Row {item.line}: {item.source}; {item.terms.join(", ")}; {item.decision};
            {item.amount_cents === null ? "invalid amount" : `$${(item.amount_cents / 100).toFixed(2)}`}; {item.decided_on}</p>
          {#if item.candidate_uuid}
            <p>Candidate: {item.candidate_email || "email unavailable"} ({item.candidate_uuid}; {item.candidate_status || "status unavailable"})</p>
            <p>{item.has_active_application ? "Attaches to existing active application without overwriting it." : "History-only record: will not create an active application or enable banking."}</p>
          {/if}
          {#if item.already_imported}<p>Already imported.</p>{/if}
          {#if item.retry_pending}<p>Interrupted import — ready to retry.</p>{/if}
          {#if item.historical_payment}<p>Past-payment evidence will be retained as a historical note.</p>{/if}
          {#if item.errors.length}<p>Requires review: {item.errors.join("; ")}</p>{/if}
          {#if historyResults[item.digest]}<p>Result: {historyResults[item.digest]}</p>{/if}
          <button class="secondary" aria-label={`Confirm and import row ${item.line}`}
            onclick={() => importHistoryRow(item)}
            disabled={!historyPreview.import_available || !item.candidate_uuid || item.errors.length > 0
              || item.already_imported || !!historyResults[item.digest] || historyImport.busy || historyPreviewAction.busy}>
            Confirm and import
          </button>
          {#if item.candidate_uuid && (item.has_history || historyResults[item.digest])}
            <button class="secondary" aria-label={`View history for row ${item.line}`}
              onclick={() => viewAccountHistory(item.candidate_uuid)} disabled={historyLoad.busy}>
              View account history
            </button>
          {/if}
          {#if item.candidate_uuid && historyDetails[item.candidate_uuid]}
            <pre>{JSON.stringify(historyDetails[item.candidate_uuid], null, 2)}</pre>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
</div>
<div class="card">
  <h3>WFNI weights</h3>
  {#if weightsConfigured === false}
    <p>These are draft default weights. Review and save them before they are used for scoring.</p>
  {:else if weightsConfigured}
    <p>These are the saved scoring weights. Review changes before saving.</p>
  {/if}
  <Status action={loadWeights} />
  {#if loadWeights.error}<button class="secondary" onclick={fetchWeights}>Retry loading weights</button>{/if}
  <textarea rows="8" placeholder="field,answer,points" aria-label="WFNI weights CSV" bind:value={weights}
    disabled={weightsConfigured === null || loadWeights.busy}></textarea>
  <button class="primary" onclick={save} disabled={saveWeights.busy || weightsConfigured === null || loadWeights.busy}>Save WFNI weights</button>
  <Status action={saveWeights} />
</div>
<Status action={load} />
{#if page}
  {#each page.items as item (item.uuid)}
    <SapApplicationCard {item} review={report.find(r => r.uuid === item.uuid)} onchange={reload} />
  {/each}
  {#if page.next_cursor}
    <button class="secondary" onclick={() => { cursor = page.next_cursor; reload(); }}>Next page</button>
  {/if}
{/if}
