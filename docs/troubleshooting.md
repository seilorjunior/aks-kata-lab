# Troubleshooting tree

Start with the read-only checks, then follow the first branch that matches. Details and causes are in [known-issues.md](known-issues.md).

```text
bash scripts/bash/lab.sh doctor        (PowerShell: .\scripts\ps1\lab.ps1 -Action Doctor)
|
+-- FAIL azure cli ................ upgrade Azure CLI to 2.80.0 or later
+-- FAIL subscription ............. az login, then az account set --subscription <id>
+-- FAIL kubernetes ............... choose a region with a stable >= 1.34 (Capacity action) or clear KubernetesVersion
+-- FAIL vm size / vCPU quota ..... request quota, pick another region or VM size  -> known-issues #13
+-- WARN preview feature .......... expected before the first deploy; prepare-provision registers it
+-- FAIL api server access ........ set ApiServerAuthorizedIpRanges (["auto"] = this machine only)
|
all PASS, azd up fails?
+-- "Missing AZURE_SUBSCRIPTION_ID" ............... known-issues #2
+-- "Forbidden" from az group exists .............. known-issues #3
+-- Ownership tags do not match ................... the group is not this lab's; choose other names, never delete it
+-- Kata pool does not come up .................... known-issues #12 and #13 (image 202611.13.0+, feature registered first)

azd up works, an exercise fails?
+-- kubectl cannot connect ........ your IP changed; update ApiServerAuthorizedIpRanges and rerun azd provision
+-- pods Pending .................. known-issues #10
+-- RuntimeClass or node label missing ............ known-issues #12
+-- benchmark refuses cold mode ................... known-issues #5 (template already initialized)
+-- sizeLimit not enforced ........................ known-issues #14 (documented preview behavior)

Done or stuck?
+-- lab.sh status ................. shows power state and warns after LAB_MAX_HOURS (default 8)
+-- lab.sh stop / start ........... pause compute billing
+-- azd down ...................... deletes the whole dedicated group after ownership checks
```

## Azure CLI extension permission errors on Windows

If preparation fails with `WinError 5` while Azure CLI loads extension metadata
(for example, `aigateway-1.0.0b34.dist-info`), the failure is local, before AKS
provisioning. Use a separate extension directory for this lab without deleting
the existing extension or changing its permissions:

```powershell
$env:AZURE_EXTENSION_DIR = Join-Path $env:LOCALAPPDATA 'aks-kata-lab\azure-cli-extensions'
New-Item -ItemType Directory -Path $env:AZURE_EXTENSION_DIR -Force | Out-Null
az account show --query state -o tsv
.\scripts\ps1\lab.ps1 -Action Preview
```

Run these commands in the same terminal. The variable also applies to Azure CLI
processes launched by azd hooks; it does not change your Azure login or select a
different subscription. This directory does not include extensions from the
original directory. Keep the variable set when running `azd up` in that terminal.
Closing the terminal removes this session-only override. The preview preparation
can register the Kata feature and update local state; it is not read-only.
An azd update notification is separate from this extension permission failure.

## Cost levers

| Lever | Effect |
| --- | --- |
| `capacity` action | Lists regions with USD per node-hour; the lab runs 2 nodes, plus disks, load balancer and egress |
| `stop` / `start` | Stops node compute; disks and the public IP still bill |
| `KATA_BUDGET_AMOUNT` and `KATA_BUDGET_EMAIL` (azd env) | Monthly budget alerts at 80% actual and 100% forecast; notification only, not a cap |
| `KATA_ENABLE_FOUNDRY=true` (azd env) | Opts in to a Foundry AI Services account and model deployment; separate model charges may apply |
| `LAB_MAX_HOURS` | Hours before `status` warns that a running lab is probably forgotten |
| `azd down` | Ends billing for everything in the dedicated group |
