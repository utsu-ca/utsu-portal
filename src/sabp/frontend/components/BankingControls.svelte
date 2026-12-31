<script>
  import { BankingReview } from "@utsu/portal";

  // The finance portal and SABP admin supply their own endpoint prefixes.
  let { paths, name = "", status = undefined, onchange = () => {} } = $props();
</script>

<div>
  <BankingReview {paths} {name} {onchange} fallbackName="The applicant" detailed
    showDetails={status !== "destroyed"}
    canFlag={status !== "destroyed" && (!status || ["on_file", "reverify_requested"].includes(status))}
    canCompare={status !== "destroyed" && (!status || status === "reverify_received")}
    showDestroy={status !== "destroyed" && !!paths.destroy}
    labels={{
      details: "View banking details", flagClass: "primary",
      flag: status === "reverify_requested" ? "Send the request again" : "Banking failed validation",
      review: "Review new details", confirmAccept: "Replace the active banking details with the new details?",
    }} />
</div>
