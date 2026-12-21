# Evidence P0-04 — GitOps bootstrap (ArgoCD core + profiles) (2026-12-21)

Environment: kind `opspilot` (Kubernetes v1.37.0, arm64) on OrbStack, ArgoCD core v3.6.7, branch `feat/P0-04-gitops` pushed to `github.com/DoNotChoke/OpsPilot`.

## 1. `make up PROFILE=core` → nginx pod Running
```text
$ make up PROFILE=core
uv run python scripts/gitops.py up core --context kind-opspilot
profile core: applying core at feat/P0-04-gitops
$ kubectl --context kind-opspilot apply -k .../infra/argocd/install --server-side --force-conflicts
customresourcedefinition.apiextensions.k8s.io/applications.argoproj.io serverside-applied
...                                                     # (ArgoCD core objects)
appproject.argoproj.io/opspilot serverside-applied
$ kubectl --context kind-opspilot -n argocd wait --for=condition=Available deploy --all --timeout=180s
$ kubectl --context kind-opspilot -n argocd rollout status statefulset/argocd-application-controller --timeout=180s
$ kubectl --context kind-opspilot apply -f -
application.argoproj.io/root-core created
$ kubectl ... annotate applications -l opspilot.io/profile=core argocd.argoproj.io/refresh=normal --overwrite
waiting for: root-core: Unknown/Unknown
All 2 applications Synced/Healthy: nginx-smoke, root-core

$ kubectl get applications -n argocd -o wide
NAME          SYNC STATUS   HEALTH STATUS   REVISION                                   PROJECT
nginx-smoke   Synced        Healthy         405473b4d2ee3700969d41334a4b386dcef746cf   opspilot
root-core     Synced        Healthy         405473b4d2ee3700969d41334a4b386dcef746cf   opspilot

$ kubectl get pods -n smoke
NAME                          READY   STATUS    RESTARTS   AGE
nginx-smoke-84fbfb58c-nwchb   1/1     Running   0          39s
```

A second `make up` after pushing a new commit waits for the new revision instead of reporting the old sync:
```text
application.argoproj.io/root-core unchanged
waiting for: nginx-smoke: Synced/Healthy (old revision); root-core: Synced/Healthy (old revision)
All 2 applications Synced/Healthy: nginx-smoke, root-core
```

## 2. `make status` detects the enabled profile
```text
$ make status
uv run python scripts/status.py --context kind-opspilot
Profile: core (budget 6.0 GiB)

NAMESPACE                 PODS      REQUESTS
argocd                       4        528 Mi
kube-system                  8        290 Mi
smoke                        1         16 Mi
local-path-storage           1          0 Mi
--------------------------------------------
TOTAL                       14      0.81 GiB / 6.0 GiB (14%) OK
```

## 3. Includes: `make up PROFILE=agent` also applies core; `make down PROFILE=agent` keeps core
```text
$ make up PROFILE=agent
application.argoproj.io/root-core unchanged
application.argoproj.io/root-agent created
waiting for: root-agent: Unknown/Unknown
All 3 applications Synced/Healthy: nginx-smoke, root-agent, root-core
$ make status | head -1
Profile: agent (budget 11.0 GiB)

$ make down PROFILE=agent
$ kubectl --context kind-opspilot -n argocd delete application root-agent --ignore-not-found --wait --timeout=600s
application.argoproj.io "root-agent" deleted
$ kubectl --context kind-opspilot -n argocd wait --for=delete applications -l opspilot.io/profile=agent --timeout=600s
profile agent is down (profiles it includes stay up)
$ kubectl get applications -n argocd
NAME          SYNC STATUS   HEALTH STATUS
nginx-smoke   Synced        Healthy
root-core     Synced        Healthy
```

## 4. `make down PROFILE=core` → nginx namespace and pods cleaned up
```text
$ make down PROFILE=core
$ kubectl --context kind-opspilot -n argocd delete application root-core --ignore-not-found --wait --timeout=600s
application.argoproj.io "root-core" deleted
$ kubectl --context kind-opspilot -n argocd wait --for=delete applications -l opspilot.io/profile=core --timeout=600s
$ kubectl get applications -n argocd
No resources found in argocd namespace.
$ kubectl get ns smoke
Error from server (NotFound): namespaces "smoke" not found
$ make status
argocd                       4        528 Mi
kube-system                  8        290 Mi
local-path-storage           1          0 Mi
TOTAL                       13      0.80 GiB / 6.0 GiB (13%) OK
```

## 5. Clear errors
```text
$ make up PROFILE=foo
uv run python scripts/gitops.py up foo --context kind-opspilot
unknown profile: foo (available: core, agent, data, ml)
make: *** [up] Error 1

$ git commit --allow-empty -m "tmp: unpushed probe" && make up PROFILE=core     # commit reverted afterwards
branch feat/P0-04-gitops has unpushed commits (or is behind origin); run: git push
(ArgoCD deploys from origin; ALLOW_UNPUSHED=1 to skip)
make: *** [up] Error 1
```

## 6. Checkpoint B — rebuild from scratch, no manual steps (1m41s)
```text
$ time (make cluster-down && make cluster-up && make up PROFILE=core)
Deleting cluster "opspilot" ...
Deleted nodes: ["opspilot-control-plane"]
...
 • Ready after 16s 💚
node/opspilot-control-plane condition met
uv run python scripts/gitops.py up core --context kind-opspilot
profile core: applying core at feat/P0-04-gitops
$ kubectl --context kind-opspilot apply -k .../infra/argocd/install --server-side --force-conflicts
ArgoCD CRDs not ready yet; waiting and applying again
$ kubectl --context kind-opspilot wait --for=condition=Established crd/applications.argoproj.io crd/appprojects.argoproj.io --timeout=60s
customresourcedefinition.apiextensions.k8s.io/applications.argoproj.io condition met
customresourcedefinition.apiextensions.k8s.io/appprojects.argoproj.io condition met
$ kubectl --context kind-opspilot apply -k .../infra/argocd/install --server-side --force-conflicts
...
application.argoproj.io/root-core annotated
waiting for: root-core: Unknown/Unknown
waiting for: nginx-smoke: Synced/Progressing
All 2 applications Synced/Healthy: nginx-smoke, root-core
( make cluster-down && make cluster-up && make up PROFILE=core; )  3.27s user 0.44s system 3% cpu 1:41.57 total
```

## 7. `make lint typecheck test`
```text
All checks passed!
Success: no issues found in 11 source files
83 passed in 0.92s
```
Tests added: `tests/test_gitops.py` covers the profile chain (includes, diamonds, cycles, unknown), the root Application manifest, the push check, readiness (sync, health, stale revision, missing children), `helm template` of the chart for every profile, and that component paths exist. `tests/test_status.py` covers active-profile detection. CI now installs helm 4.3.3, so the chart test runs there too.
