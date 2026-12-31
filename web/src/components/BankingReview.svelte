<script>
  import Status from "./Status.svelte";
  import { Action } from "../lib/action.svelte.js";
  import { api, downloadReport } from "../lib/api.js";

  let {
    paths, name = "", fallbackName, onchange = () => {}, showDetails = false, canFlag = false,
    canCompare = false, showDestroy = false, clearOnFlag = false, detailed = false, labels,
  } = $props();

  const details = new Action(), flag = new Action(), compare = new Action(), accept = new Action(),
    cheque = new Action(), destroy = new Action();
  let numbers = $state(null), comparison = $state(null);

  const viewDetails = () => details.run(async () => { numbers = await api(paths.details); });
  const requestVerification = () => flag.run(async () => {
    await api(paths.flag, { method: "POST" });
    if (clearOnFlag) numbers = null;
    await onchange();
  }, `${name || fallbackName} was emailed a link to re-enter their banking information and upload a void cheque.`);
  const review = () => compare.run(async () => {
    comparison = await api(paths.pending);
    numbers = null;
  });
  const downloadCheque = () => cheque.run(() => downloadReport(paths.cheque, "void-cheque.pdf"));
  const acceptPending = () => accept.run(async () => {
    if (!confirm(labels.confirmAccept)) return;
    await api(paths.accept, { method: "POST", body: { confirm: true, revision: comparison.revision } });
    comparison = null;
    await onchange();
  }, "New banking details accepted.");
  const destroyDetails = () => destroy.run(async () => {
    if (!confirm("Remove banking details from the active store? Backups and database history are not erased.")) return;
    await api(paths.details, { method: "DELETE", body: { confirm: true } });
    numbers = comparison = null;
    await onchange();
  }, "Banking details removed from the active store.");
</script>

{#if showDetails}<button class="secondary" onclick={viewDetails} disabled={details.busy}>{labels.details}</button>{/if}
{#if canFlag}<button class={labels.flagClass} onclick={requestVerification} disabled={flag.busy}>{labels.flag}</button>{/if}
{#if canCompare}<button class="secondary" onclick={review} disabled={compare.busy}>{labels.review}</button>{/if}
{#if showDestroy}<button class="danger" onclick={destroyDetails} disabled={destroy.busy}>Destroy banking details</button>{/if}
<Status action={details} />
<Status action={flag} />
<Status action={compare} />
{#if detailed}<Status action={destroy} />{/if}
{#if numbers}
  {#if detailed}
    <dl class="bank-details">
      <dt>Institution</dt><dd>{numbers.institution_number}</dd>
      <dt>Transit</dt><dd>{numbers.transit_number}</dd>
      <dt>Account</dt><dd>{numbers.account_number}</dd>
    </dl>
  {:else}
    <p>Institution {numbers.institution_number}, transit {numbers.transit_number}, account {numbers.account_number}</p>
  {/if}
{/if}
{#if comparison}
  <table class={detailed ? "grid bank-details" : "grid"}>
    <thead><tr><th></th><th>On file</th><th>Newly submitted</th></tr></thead>
    <tbody>
      <tr><th>Institution</th><td>{comparison.active.institution_number}</td><td>{comparison.pending.institution_number}</td></tr>
      <tr><th>Transit</th><td>{comparison.active.transit_number}</td><td>{comparison.pending.transit_number}</td></tr>
      <tr><th>Account</th><td>{comparison.active.account_number}</td><td>{comparison.pending.account_number}</td></tr>
    </tbody>
  </table>
  {#if detailed}<p class="help">Void cheque: PDF, {Math.round(comparison.void_cheque.size / 1024)} KB, SHA-256 {comparison.void_cheque.sha256.slice(0, 12)}…</p>{/if}
  <button class="secondary" onclick={downloadCheque} disabled={cheque.busy}>Download void cheque (PDF)</button>
  <button class="primary" onclick={acceptPending} disabled={accept.busy}>Accept new details</button>
  <Status action={cheque} />
  <Status action={accept} />
{/if}
