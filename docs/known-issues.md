# Known issues

Real problems hit while building and running this lab, each as symptom, cause, and fix. For the full guide see the [README](../README.md); for the quick path see [10-minute-start.md](10-minute-start.md).

Reminder: Kata v2 on AKS is a public preview, so some failures below are availability, quota, or rollout problems rather than lab bugs.

Contents: [azd login](#1-azd-login-is-not-a-command) | [Missing subscription](#2-preprovision-fails-with-missing-azure_subscription_id) | [Forbidden](#3-az-group-exists-returns-forbidden) | [kubectl JSON](#4-verify-fails-with-additional-text-encountered-after-finished-reading-json-content) | [Cold baseline](#5-benchmark-says-cold-baseline-is-no-longer-valid) | [python3 on Windows](#6-python3-does-not-run-on-windows) | [Offline suite refuses to run](#7-powershell-offline-suite-refuses-to-run) | [CRLF in .sh](#8-bash-fails-with-r-command-not-found) | [azd preview](#9-azd-provision---preview-still-ran-a-hook) | [Pending pods](#10-pods-stay-pending) | [Template](#11-deleting-the-template-daemonset-did-not-restore-cold-starts) | [Missing v2 class](#12-missing-v2-runtimeclass-or-node-label) | [Quota and rollout](#13-quota-capacity-or-region-rollout-failures) | [sizeLimit](#14-the-workspace-sizelimit-is-not-enforced-in-a-kata-v2-guest) | [az.cmd](#15-python-cannot-find-az-on-windows)

## 1. `azd login` is not a command

- **Symptom:** `azd login` fails.
- **Cause:** the command was removed from azd.
- **Fix:** run `azd auth login`. Also run `az login`, because the preview-registration and Kubernetes hooks use Azure CLI authentication.

## 2. Preprovision fails with "Missing AZURE_SUBSCRIPTION_ID"

- **Symptom:** the first `azd provision` (or `azd up`) failed in the `preprovision` hook with `Missing AZURE_SUBSCRIPTION_ID`.
- **Cause:** hooks run before azd prompts for a subscription and region, so the values did not exist yet. `azd auth login` does not select a deployment subscription.
- **Fix:** the hook now proposes the current Azure CLI subscription (only if it can read resource groups) and the region from [lab.config.json](../lab.config.json), and asks for approval before saving them. Existing values are not overwritten. Or set them yourself first:

```powershell
azd env set AZURE_SUBSCRIPTION_ID '<subscription id>'
azd env set AZURE_LOCATION '<region>'
azd provision
```

The error occurs before any feature registration or resource creation, so no cleanup is needed. Non-interactive runs should set both values in advance.

## 3. `az group exists` returns Forbidden

- **Symptom:** a `Forbidden` error when the lab checks the resource group.
- **Cause:** the default Azure CLI subscription was a shared one the signed-in user could not read.
- **Fix:** find a subscription you can use, then save it in the azd environment:

```powershell
.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter 'dev'
azd env set AZURE_SUBSCRIPTION_ID '<subscription id>' --environment <env>
azd provision
```

```bash
bash scripts/bash/lab.sh subscriptions --filter 'dev'
```

`Subscriptions` checks read access and refuses to probe more than 20 at once, so narrow the list with `-Filter` / `--filter`. Read access is necessary but not sufficient: you also need rights to create resources, quota, and the Kata preview. If `.lab\state.json` already exists for a different subscription, the hook rejects the mismatch; clean up the earlier lab first.

## 4. Verify fails with "Additional text encountered after finished reading JSON content"

- **Symptom:** `Verify` failed while loading the pod manifests.
- **Cause:** kubectl 1.36 prints one JSON object per manifest document for `kubectl create --dry-run=client -o json` instead of a single `List`, and the loader expected a `List`.
- **Fix:** fixed. The loader now handles both output shapes, and the offline tests cover both so a kubectl upgrade cannot silently break it again.

## 5. Benchmark says "Cold baseline is no longer valid"

- **Symptom:** `Benchmark -Mode cold` stops with `Cold baseline is no longer valid ... use -Mode template`.
- **Cause:** `InitializeTemplate` was already requested. A host template changes startup for every later pod, so a cold measurement is no longer cold.
- **Fix:** the default `-Mode auto` (`--mode auto`) measures cold before a template exists and template afterwards. For a new cold baseline, recreate the pool (see issue 11). Cold mode trusts that nobody initialized a template out of band; it is not host-level attestation.

## 6. `python3` does not run on Windows

- **Symptom:** `python3` opens the Microsoft Store or exits without running.
- **Cause:** on Windows, `python3` can be the Microsoft Store stub rather than a real interpreter.
- **Fix:** use `python`. The test scripts auto-detect a working interpreter.

## 7. PowerShell offline suite refuses to run

- **Symptom:** `test-offline.ps1` refuses to run while a lab exists.
- **Cause:** a live `.lab\state.json` would be touched by the mocked tests.
- **Fix:** fixed. The suite detects the live state and reruns itself from a clean temporary copy, so your real state, kubeconfig, and results are never touched.

## 8. Bash fails with `$'\r': command not found`

- **Symptom:** `.sh` scripts fail with `$'\r': command not found`.
- **Cause:** CRLF line endings in a `.sh` file break Bash.
- **Fix:** [.gitattributes](../.gitattributes) forces LF line endings. If you still see it, re-checkout the files after the attribute is in place. Do not mix Windows and WSL tools, kubeconfigs, or concurrent sessions against one workspace: install and authenticate the Linux CLI tools inside WSL.

## 9. `azd provision --preview` still ran a hook

- **Symptom:** a "preview" changed subscription state or local files.
- **Cause:** `azd provision --preview` is an ARM preview, but it can still execute the mutating `preprovision` hook (subscription feature registration and local state changes).
- **Fix:** do not treat it as read-only. Inspect [infra](../infra) and [azure.yaml](../azure.yaml) instead. PowerShell `-WhatIf` and Bash `--dry-run` only display an action; they do not run azd or hooks, and they are not a cloud readiness check.
- **Prepared preview:** `.\scripts\ps1\lab.ps1 -Action Preview` or `bash scripts/bash/lab.sh preview` runs preprovision first so the ownership token and authorized IP range are populated. This preparation still requires approval and can register the feature and write local state.

## 10. Pods stay Pending

- **Symptom:** pods in `kata-lab` are `Pending`; only about three Kata pods fit.
- **Cause:** the lab has one Kata node of 4 vCPUs. Each lab pod requests 1 CPU and 2 GiB, and a templated guest is fixed at 2 GiB and 2 vCPUs regardless of pod limits. The idle isolation pods (normal, guest-a, guest-b) reserve about 6 GiB and 3 cores together.
- **Fix:** do not lower requests blindly. Let the next action remove the idle pods (the scenario, demo, and benchmark actions do), run the actions sequentially, and not concurrently, and inspect with `kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab describe pod <name>` for quota, CPU, memory, taints, and runtime overhead.

## 11. Deleting the template DaemonSet did not restore cold starts

- **Symptom:** after removing `kata-lab-template-init`, startup is still fast.
- **Cause:** the template lives on the node host. Removing the DaemonSet does not erase it.
- **Fix:** recreate the disposable lab, or at least the Kata pool, for a repeatable cold baseline. The scripts never delete host template files. If the initializer reports an incomplete template, inspect the node manually or recreate the lab.

## 12. Missing v2 RuntimeClass or node label

- **Symptom:** `kata-vm-isolation-v2` RuntimeClass or the `kubernetes.azure.com/kata-vm-isolation-v2` node label is missing.
- **Cause:** the preview feature `Microsoft.ContainerService/KataVMIsolationV2Preview` was not registered before the pool was created, or the node image is older than `202611.13.0`. Image upgrades do not retrofit pools created before registration.
- **Fix:** register the feature, wait for it to finish, refresh the provider, then create a fresh pool (or recreate the lab). Never forge node labels or create a synthetic RuntimeClass to bypass eligibility. See [preview-watch.md](preview-watch.md).

## 13. Quota, capacity, or region rollout failures

- **Symptom:** deployment fails or the Kata pool does not come up; preflight or postprovision reports a quota, SKU, or image problem.
- **Cause:** one or more of: not enough regional or VM family vCPU quota (the defaults need 6 vCPUs, plus surge headroom); a Kata VM size without nested virtualization support; the node image `202611.13.0` or later not yet rolled out in the chosen region. Preview availability varies by region.
- **Fix:** run `.\scripts\ps1\lab.ps1 -Action Doctor` (or `bash scripts/bash/lab.sh doctor`; `Preflight` is the shorter variant), which is read-only but does not reserve capacity. Request quota, change `AZURE_LOCATION` to a region with the required image (check the [Azure Linux rollout page](https://releases.aks.azure.com/AzureLinux)), or choose another supported VM size in [lab.config.json](../lab.config.json). Created resources remain billable until `azd down`.

## 14. The /workspace `sizeLimit` is not enforced in a Kata v2 guest

- **Symptom:** the memory-backed `/workspace` emptyDir is declared with `sizeLimit: 128Mi` ([manifests/isolation.yaml](../manifests/isolation.yaml)), yet a 160 MiB write inside a Kata v2 guest succeeded. In a normal runc pod on the same lab, the same write stops at about 127 MiB.
- **Cause:** the size limit of a memory-backed emptyDir is not enforced at write time inside the Kata v2 guest, so it does not behave like it does for a runc container. This was observed on one cluster; the underlying mechanism was not investigated.
- **Fix:** do not rely on `sizeLimit` as a hard cap in Kata. The real bounds are the pod memory limit (2 GiB in this lab) and kubelet eviction. Treat the 128 MiB figure as a declared intent, and size memory limits for the data you expect.

## 15. Python cannot find `az` on Windows

- **Symptom:** Python code that launches `az` through `subprocess` fails on Windows as if the command did not exist.
- **Cause:** on Windows `az` is `az.cmd`, and a bare `az` is not found by process creation.
- **Fix:** resolve the executable with `shutil.which` before running it. This is fixed in [demo/labkit.py](../demo/labkit.py).
