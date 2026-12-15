# Test deferred delivery with Microsoft Graph

[The probe](../tools/graph_probe.py) uses only the Python standard library.
Phase A creates a test draft and attempts to remove it. Phase B sends a real message.

## What it proves

The Graph executor sets **PidTagDeferredSendTime** on an Exchange draft
using `singleValueExtendedProperties` with ID `SystemTime 0x3FEF`. Exchange
can then deliver the message while the Mac sleeps. The probe checks three
capabilities on your tenant.

1. **Delegated device-code sign-in works** for a mailbox on this tenant with
   `Mail.ReadWrite` + `Mail.Send` + `offline_access` (offline_access is what
   later gives `email_mcp/graph.py` a refresh token for silent reconcile).
2. **The MIME-create path is open**: `POST /v1.0/me/messages` with
   `Content-Type: text/plain` and a base64-encoded RFC-822 body creates a
   draft from *our* frozen `.eml` bytes — the executor never re-composes.
3. **The extended property round-trips**: PATCHing `SystemTime 0x3FEF` onto
   the draft succeeds and a `GET … $expand=singleValueExtendedProperties`
   reads the same timestamp back. Tenants can silently strip or reject
   extended MAPI properties; the round-trip is the proof they didn't.

Phase A runs by default. It sends no mail. Check for a cleanup warning
and remove the test draft manually if necessary. The result shows
`deferred_send_honored: "untested"` until you test delivery.

Phase B (`--live`) repeats the sequence with the deferred time ~3 minutes
out, then `POST …/send`. The final verdict field is deliberately left to a
human: the message should land in your own inbox ~3 minutes later **even if
you close the laptop lid the moment the probe prints its instructions** —
that lid-closed arrival is the entire point of the executor.

## Running it against CERN

```bash
python3 tools/graph_probe.py --tenant cern.ch --client-id <APP_ID>
# Phase B, once Phase A is green:
python3 tools/graph_probe.py --tenant cern.ch --client-id <APP_ID> --live
```

Any Python 3.10+ works; no venv or install needed (stdlib only).

**Tenant.** `cern.ch` resolves as the tenant domain. If it doesn't, fetch the
tenant GUID from
`https://login.microsoftonline.com/cern.ch/v2.0/.well-known/openid-configuration`
(the GUID appears in the `issuer` URL) and pass that instead. The default
`organizations` also works for a first try — Microsoft routes you to the
right tenant after you type your CERN address.

**Client id.** There is deliberately **no baked-in GUID**. The flow needs a
*public client* app registration that the tenant allows for device-code
sign-in:

- *Clean path:* register your own app (portal.azure.com → App registrations:
  single-tenant, delegated `Mail.ReadWrite` + `Mail.Send`, "Allow public
  client flows" = **Yes**) — if CERN lets ordinary users register apps.
- *Managed-tenant path:* ask the tenant admins (Service Desk → M365 team)
  which application id is approved for device-code use. CERN may require an
  admin-consented, approved id — an AADSTS650052/65001-style consent error
  in the verdict means exactly that.
- *The Azure-CLI trick (last resort):* Microsoft's own first-party client ids
  are pre-consented on many tenants, e.g. Azure CLI
  `04b07795-8ddb-461a-bbee-02f9e1bf7b46`. It often works — and it carries
  real risks: using a first-party id outside its product looks like token
  abuse to a security team, Conditional Access can block it selectively, and
  a refusal proves nothing about the capability itself (only that *that id*
  is blocked). If you use it, say so when reading the verdict.

**CERN SSO caveats.** The device-code page (`microsoft.com/devicelogin`)
hands off to CERN's federated sign-in, so expect the CERN SSO screen plus
2FA in the browser — the probe just polls until that completes. Conditional
Access policies commonly disallow the device-code grant class entirely
(it's a known phishing vector); if so the verdict carries the AADSTS error
verbatim — that is a *policy* NO, worth one round with the admins before
accepting it as final. The probe also assumes the mailbox lives in Exchange
Online; if the account's mail is still on a legacy/on-prem service,
`/me/messages` fails and the verdict's `reason` will show a Graph
`MailboxNotEnabledForRESTAPI`-style error — also a NO for this design.

## Reading the verdict

The probe prints one JSON object (pretty by default, compact with `--json`)
and exits 0 for YES, 1 for NO:

```json
{
  "probe": "YES",
  "tenant": "cern.ch",
  "client_id": "…",
  "scopes_granted": "Mail.ReadWrite Mail.Send",
  "mime_create": true,
  "extended_prop_roundtrip": true,
  "deferred_send_honored": "untested",
  "reason": ""
}
```

- `probe` — YES iff `mime_create` **and** `extended_prop_roundtrip` are true.
- `scopes_granted` — what the token actually carries; if the tenant trimmed
  a requested scope, it shows here.
- `deferred_send_honored` — `"untested"` in Phase A; in Phase B it becomes
  `"awaiting human confirmation"` and *you* close the loop: lid shut,
  message arrives ~3 minutes later → fully green. (A Phase-B message that
  arrives *immediately* means the property was stored but ignored — treat
  as NO for the executor even though `probe` says YES.)
- `reason` — empty on success; otherwise the exact failure, with AADSTS
  codes and Graph error codes passed through verbatim so an admin ticket
  can quote them.
- A failed Phase-A run tries to delete its draft anyway; if cleanup fails
  you'll see a stderr warning — remove the probe draft from Drafts by hand.

## Choosing an executor

Use `executor = "graph"` for an identity only after confirming delayed delivery
in Phase B. A Phase A pass alone verifies that Exchange stores the property.
If the probe fails or delivery happens immediately, keep the local `launchd`
executor and make sure the Mac is awake at the scheduled time.
See the [standard server reference](reference.md) for scheduling and recovery.
