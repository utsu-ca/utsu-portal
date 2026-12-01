<script>
  import Status from "../../../components/Status.svelte";
  import { Action } from "../../../lib/action.svelte.js";
  import { api, downloadReport } from "../../../lib/api.js";

  // Banking for one unpaid refund. When the details on file are wrong, finance emails the member a single-use link to
  // re-enter them with a void cheque, then compares and accepts the replacement here; the payout waits until then.
  let { item, onchange = async () => {} } = $props();

  const base = () => `/finance/fees/refunds/${encodeURIComponent(item.id)}/banking`;
  const details = new Action(), flag = new Action(), compare = new Action(), accept = new Action(), cheque = new Action();
  let numbers = $state(null), comparison = $state(null);

  const unpaid = () => ["refund_requested", "refund_approved"].includes(item.status);
  const canFlag = () => unpaid() && ["on_file", "reverify_requested"].includes(item.banking_status);
  const canCompare = () => unpaid() && item.banking_status === "reverify_received";

  const showDetails = () => details.run(async () => { numbers = await api(base()); });

  const incorrect = () => flag.run(async () => {
    await api(base() + "/reverify", { method: "POST" });
    numbers = null;
    await onchange();
  }, `${item.name || "The member"} was emailed a link to re-enter their banking information and upload a void cheque.`);

  const review = () => compare.run(async () => {
    comparison = await api(base() + "/pending");
    numbers = null;
  });

  const downloadCheque = () => cheque.run(() => downloadReport(base() + "/cheque", "void-cheque.pdf"));

  const acceptPending = () => accept.run(async () => {
    if (!confirm("Replace the banking details on file with the new details?")) return;
    await api(base() + "/accept", { method: "POST", body: { confirm: true, revision: comparison.revision } });
    comparison = null;
    await onchange();
  }, "New banking details accepted.");
</script>

{#if ["on_file", "reverify_requested", "reverify_received"].includes(item.banking_status)}
  <button class="secondary" disabled={details.busy} onclick={showDetails}>Show banking details</button>
{/if}
{#if canFlag()}
  <button class="secondary" disabled={flag.busy} onclick={incorrect}>
    {item.banking_status === "reverify_requested" ? "Send the banking link again" : "Banking details are incorrect"}
  </button>
{/if}
{#if canCompare()}
  <button class="secondary" disabled={compare.busy} onclick={review}>Review new banking details</button>
{/if}
<Status action={details} />
<Status action={flag} />
<Status action={compare} />
{#if numbers}
  <p>Institution {numbers.institution_number}, transit {numbers.transit_number}, account {numbers.account_number}</p>
{/if}
{#if comparison}
  <table class="grid">
    <thead><tr><th></th><th>On file</th><th>Newly submitted</th></tr></thead>
    <tbody>
      <tr><th>Institution</th><td>{comparison.active.institution_number}</td><td>{comparison.pending.institution_number}</td></tr>
      <tr><th>Transit</th><td>{comparison.active.transit_number}</td><td>{comparison.pending.transit_number}</td></tr>
      <tr><th>Account</th><td>{comparison.active.account_number}</td><td>{comparison.pending.account_number}</td></tr>
    </tbody>
  </table>
  <button class="secondary" disabled={cheque.busy} onclick={downloadCheque}>Download void cheque (PDF)</button>
  <button class="primary" disabled={accept.busy} onclick={acceptPending}>Accept new details</button>
  <Status action={cheque} />
  <Status action={accept} />
{/if}
