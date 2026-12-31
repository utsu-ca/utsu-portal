<script>
  import { Action, api, Status } from "@utsu/portal";

  const load = new Action(), act = new Action();
  let candidates = $state([]), batches = $state([]), candidateCursor = $state(null), batchCursor = $state(null);
  let selected = $state({}), effectiveDate = $state(new Date().toISOString().slice(0, 10)), requestId = $state("");
  let pending = $state(null);
  let submissions = $state({}), outcomes = $state({});
  const selectedItems = $derived(candidates.filter(item => selected[item.uid]));

  async function fetchCandidates(cursor = "") {
    const page = await api("/finance/sap/payouts/candidates?limit=100&cursor=" + encodeURIComponent(cursor));
    candidates = cursor ? [...candidates, ...page.items] : page.items;
    candidateCursor = page.next_cursor;
  }
  async function fetchBatches(cursor = "") {
    const page = await api("/finance/sap/payouts/batches?limit=50&cursor=" + encodeURIComponent(cursor));
    batches = cursor ? [...batches, ...page.items] : page.items;
    batchCursor = page.next_cursor;
  }
  const refresh = () => load.run(async () => { await fetchCandidates(); await fetchBatches(); });
  refresh();

  const prepare = () => act.run(async () => {
    if ((!selectedItems.length && !pending) || !effectiveDate) throw new Error("Select at least one eligible award and an effective date.");
    if (!confirm("Reserve these awards for this batch? No EFT file will be generated.")) return;
    if (!requestId) {
      requestId = crypto.randomUUID();
      pending = { effective_date: effectiveDate,
        items: selectedItems.map(item => ({ uid: item.uid, revision: item.application_revision })) };
    }
    await api(`/finance/sap/payouts/batches/${requestId}`, { method: "PUT", body: {
      ...pending
    } });
    requestId = "";
    pending = null;
    selected = {};
    await refresh();
  });

  const cancel = id => act.run(async () => {
    if (!confirm("Cancel this unexported batch and release its reservations?")) return;
    await api(`/finance/sap/payouts/batches/${id}/cancel`, { method: "POST", body: { confirm: true } });
    if (requestId === id) { requestId = ""; pending = null; selected = {}; }
    await refresh();
  });
  const discardRequest = () => act.run(async () => {
    if (!confirm("Cancel this interrupted request and release any reservations?")) return;
    try { await api(`/finance/sap/payouts/batches/${requestId}/cancel`, { method: "POST", body: { confirm: true } }); }
    catch (error) { if (error.status !== 404) throw error; }
    requestId = "";
    pending = null;
    selected = {};
    await refresh();
  });
  const confirmBatch = batch => act.run(async () => {
    if (!confirm("Confirm this batch after checking its recipients, amounts and date?")) return;
    await api(`/finance/sap/payouts/batches/${batch.id}/confirm`, {
      method: "POST", body: { revision: batch.revision, confirm: true }
    });
    await refresh();
  });
  const markSubmitted = batch => act.run(async () => {
    const entry = submissions[batch.id] || {};
    if (!entry.date || !entry.reference?.trim()) throw new Error("Enter the bank submission date and reference.");
    if (!confirm("Record this batch as submitted to the bank? This does not mark any payment paid.")) return;
    await api(`/finance/sap/payouts/batches/${batch.id}/submission`, { method: "POST", body: {
      revision: batch.revision, submitted_on: entry.date, reference: entry.reference
    } });
    await refresh();
  });
  const reconcile = (batch, item) => act.run(async () => {
    const entry = outcomes[item.award_id] || {};
    if (!entry.outcome || !entry.reference?.trim()) throw new Error("Choose an outcome and enter its evidence reference.");
    if (!confirm(`Record ${entry.outcome} for this payment?`)) return;
    await api(`/finance/sap/payouts/batches/${batch.id}/items/${item.award_id}/outcome`, { method: "POST", body: {
      revision: batch.revision, outcome: entry.outcome, reference: entry.reference
    } });
    await refresh();
  });
</script>

<div class="card">
  <h2>Payment batches and reconciliation</h2>
  <p>EFT export is blocked until the bank confirms the format and accepts a synthetic test. An award or a file
    submission is not proof of payment.</p>
  <button class="secondary" onclick={refresh} disabled={load.busy || act.busy}>Refresh payout data</button>
  <Status action={load} /><Status action={act} />
  <h3>Current approved awards</h3>
  <p>Only current approved awards with banking on file can be reserved. Historical imports are excluded.</p>
  {#each candidates as item (item.uid)}
    <label class="opt">
      <input type="checkbox" checked={!!selected[item.uid]}
        onchange={event => selected = { ...selected, [item.uid]: event.currentTarget.checked }}
        disabled={!!requestId || item.reserved || item.bank_status !== "on_file" || item.errors.length > 0 || act.busy} />
      {item.name || item.uid} — {item.amount_cents === null ? "invalid amount" : `$${(item.amount_cents / 100).toFixed(2)}`}
      — banking: {item.bank_status}{item.reserved ? " — reserved" : ""}
      {item.errors.length ? ` — ${item.errors.join("; ")}` : ""}
    </label>
  {/each}
  {#if candidateCursor}<button class="secondary" onclick={() => load.run(() => fetchCandidates(candidateCursor))}>More awards</button>{/if}
  <label for="payout-effective-date">Effective date</label>
  <input id="payout-effective-date" type="date" bind:value={effectiveDate} disabled={!!requestId} />
  <button class="primary" onclick={prepare} disabled={act.busy || load.busy || (!selectedItems.length && !pending)}>
    {requestId ? "Retry batch preparation" : "Prepare payout batch"}
  </button>
  {#if requestId}
    <p>Interrupted request: {requestId}. Retry with the same selection or cancel it.</p>
    <button class="secondary" onclick={discardRequest} disabled={act.busy}>Cancel interrupted request</button>
  {/if}
  <h3>Batches</h3>
  {#each batches as batch (batch.id)}
    <section>
      <h4>Batch {batch.id}</h4>
      <p>Status: {batch.status}{batch.stale ? " — stale; cancel and prepare again" : ""};
        effective {batch.effective_date}; total ${(batch.total_cents / 100).toFixed(2)};
        unresolved: {batch.unresolved}.</p>
      {#each batch.items as item (item.award_id)}
        <p>{item.uid}: ${(item.amount_cents / 100).toFixed(2)} — {item.state}</p>
        {#each item.history as event}
          <p>Evidence: {event.state} — {event.reference} ({event.date || new Date(event.at * 1000).toLocaleDateString()})</p>
        {/each}
        {#if batch.status === "submitted" && ["submitted", "unknown"].includes(item.state)}
          <label for={`outcome-${item.award_id}`}>Payment outcome</label>
          <select id={`outcome-${item.award_id}`} value={outcomes[item.award_id]?.outcome || ""}
            onchange={event => outcomes = { ...outcomes, [item.award_id]: {
              ...outcomes[item.award_id], outcome: event.currentTarget.value } }}>
            <option value="">Select</option>
            <option value="paid">Paid</option><option value="unknown">Unknown</option>
            <option value="returned">Returned</option><option value="rejected">Rejected</option>
          </select>
          <label for={`evidence-${item.award_id}`}>Bank evidence reference</label>
          <input id={`evidence-${item.award_id}`} value={outcomes[item.award_id]?.reference || ""}
            oninput={event => outcomes = { ...outcomes, [item.award_id]: {
              ...outcomes[item.award_id], reference: event.currentTarget.value } }} />
          <button class="secondary" onclick={() => reconcile(batch, item)} disabled={act.busy}>Record outcome</button>
        {/if}
      {/each}
      {#if batch.status === "ready"}
        <button class="secondary" onclick={() => confirmBatch(batch)} disabled={act.busy || batch.stale}>Confirm batch</button>
      {/if}
      {#if ["reserving", "ready", "confirmed", "cancelled"].includes(batch.status)}
        <button class="secondary" onclick={() => cancel(batch.id)} disabled={act.busy}>
          {batch.status === "cancelled" ? "Retry reservation release" : "Cancel unexported batch"}
        </button>
      {/if}
      {#if batch.status === "exported"}
        <label for={`submitted-${batch.id}`}>Bank submission date</label>
        <input id={`submitted-${batch.id}`} type="date" value={submissions[batch.id]?.date || ""}
          oninput={event => submissions = { ...submissions, [batch.id]: {
            ...submissions[batch.id], date: event.currentTarget.value } }} />
        <label for={`submission-reference-${batch.id}`}>Bank submission reference</label>
        <input id={`submission-reference-${batch.id}`} value={submissions[batch.id]?.reference || ""}
          oninput={event => submissions = { ...submissions, [batch.id]: {
            ...submissions[batch.id], reference: event.currentTarget.value } }} />
        <button class="secondary" onclick={() => markSubmitted(batch)} disabled={act.busy}>Record bank submission</button>
      {/if}
    </section>
  {/each}
  {#if batchCursor}<button class="secondary" onclick={() => load.run(() => fetchBatches(batchCursor))}>More batches</button>{/if}
</div>
