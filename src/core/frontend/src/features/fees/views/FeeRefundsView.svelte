<script>
  import { onMount } from "svelte";
  import Status from "../../../components/Status.svelte";
  import { Action } from "../../../lib/action.svelte.js";
  import { api, apiAllPages } from "../../../lib/api.js";
  import RefundBanking from "../components/RefundBanking.svelte";
  import { EMAIL_OUTCOMES, formatCents, formatDate, STATUS_LABELS } from "../lib/money.js";

  // Requested refunds are approved (the member is emailed that the payout is confirmed) or denied, then paid once
  // verified banking is on file (emailed again). A payout that comes back is returned to the approved queue.
  const load = new Action(), act = new Action();
  let status = $state("refund_requested"), items = $state([]), notes = $state({}), references = $state({});

  const refresh = () => load.run(async () => { items = await apiAllPages(`/finance/fees/refunds?status=${status}`); });
  onMount(refresh);

  const path = (item, suffix) => `/finance/fees/refunds/${encodeURIComponent(item.id)}/${suffix}`;
  const emailed = item => Object.entries(item.emails || {}).map(([event, email]) => `${event}: ${EMAIL_OUTCOMES[email.status] || email.status}`);

  const decide = (item, decision) => act.run(async () => {
    await api(path(item, "decision"), { method: "POST", body: { decision, note: notes[item.id] || "" } });
    await refresh();
  }, decision === "approved" ? "Refund approved; the member was told the payout is confirmed." : "Refund denied.");

  const pay = item => act.run(async () => {
    await api(path(item, "payout"), { method: "POST", body: { reference: references[item.id] || "" } });
    await refresh();
  }, "Payout recorded as sent; the member was notified.");

  const returned = item => act.run(async () => {
    if (!confirm("Mark this payout as returned and ask the member to re-verify their banking information?")) return;
    await api(path(item, "payout/returned"), { method: "POST", body: { note: notes[item.id] || "" } });
    await refresh();
  }, "Payout marked as returned. The member was emailed a link to fix their banking information.");
</script>

<div class="card">
  <h2>Fee refund requests</h2>
  <p>Refunds are paid to the requester's banking information. Viewing it is recorded in the audit log. Members are
    emailed when a refund is approved, denied or sent.</p>
  <label for="refund-status">Show</label>
  <select id="refund-status" bind:value={status} onchange={refresh}>
    {#each ["refund_requested", "refund_approved", "refunded", "denied"] as option}
      <option value={option}>{option === "refund_approved" ? "Approved, awaiting payout" : STATUS_LABELS[option]}</option>
    {/each}
  </select>
  <Status action={load} />
  <Status action={act} />
  {#each items as item (item.id)}
    <div class="card">
      <strong>{item.name || item.uuid}</strong>: {item.fee_name}, {item.session_label}
      <span class="badge">{formatCents(item.amount_cents)}</span>
      <p class="help">Requested {formatDate(item.requested_at)}. Banking: {item.banking_status.replaceAll("_", " ")}.
        {#if item.paid_at}Sent {formatDate(item.paid_at)}{item.payout_reference ? ` (${item.payout_reference})` : ""}.{/if}</p>
      {#if item.payout_returned_at}<p class="err">A payout was returned on {formatDate(item.payout_returned_at)}.</p>{/if}
      {#if item.note}<p class="help">Note: {item.note}</p>{/if}
      {#each emailed(item) as line}<p class="help">Email {line}.</p>{/each}
      {#if ["refund_requested", "refund_approved"].includes(item.status)}
        <RefundBanking {item} onchange={refresh} />
      {/if}
      {#if item.status === "refund_requested"}
        <label for={`note-${item.id}`}>Reason (required to deny; emailed to the member)</label>
        <input id={`note-${item.id}`} maxlength="500" bind:value={notes[item.id]} />
        <button class="primary" disabled={act.busy} onclick={() => decide(item, "approved")}>Approve refund</button>
        <button class="secondary" disabled={act.busy} onclick={() => decide(item, "denied")}>Deny</button>
      {:else if item.status === "refund_approved"}
        {#if item.banking_status === "on_file"}
          <label for={`ref-${item.id}`}>Payment reference (optional)</label>
          <input id={`ref-${item.id}`} maxlength="120" bind:value={references[item.id]} />
          <button class="primary" disabled={act.busy} onclick={() => pay(item)}>Mark payout sent</button>
        {:else}
          <p class="err">Payout on hold until verified banking details are on file.</p>
        {/if}
      {:else if item.status === "refunded"}
        <label for={`note-${item.id}`}>Note (optional)</label>
        <input id={`note-${item.id}`} maxlength="500" bind:value={notes[item.id]} />
        <button class="secondary" disabled={act.busy} onclick={() => returned(item)}>Payout was returned</button>
      {/if}
    </div>
  {:else}
    {#if !load.busy && !load.error}<p>No requests.</p>{/if}
  {/each}
</div>
