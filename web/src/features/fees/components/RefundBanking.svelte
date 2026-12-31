<script>
  import BankingReview from "../../../components/BankingReview.svelte";

  let { item, onchange = async () => {} } = $props();
  const base = $derived(`/finance/fees/refunds/${encodeURIComponent(item.id)}/banking`);
  const paths = $derived({
    details: base, flag: base + "/reverify", pending: base + "/pending",
    cheque: base + "/cheque", accept: base + "/accept",
  });
  const unpaid = $derived(["refund_requested", "refund_approved"].includes(item.status));
</script>

<BankingReview {paths} name={item.name} {onchange} fallbackName="The member" clearOnFlag
  showDetails={["on_file", "reverify_requested", "reverify_received"].includes(item.banking_status)}
  canFlag={unpaid && ["on_file", "reverify_requested"].includes(item.banking_status)}
  canCompare={unpaid && item.banking_status === "reverify_received"}
  labels={{
    details: "Show banking details", flagClass: "secondary",
    flag: item.banking_status === "reverify_requested" ? "Send the banking link again" : "Banking details are incorrect",
    review: "Review new banking details", confirmAccept: "Replace the banking details on file with the new details?",
  }} />
