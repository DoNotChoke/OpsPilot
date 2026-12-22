# 0003 — ArgoCD reads the GitHub repo directly; one root Application per profile

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
P0-04 needs ArgoCD on the local kind cluster to turn component groups (profiles) on and off with `make up/down PROFILE=...`. ArgoCD can only read from a git URL, not from the laptop's filesystem. The Phase 0 plan proposed an in-cluster git server because there was no remote yet. The user has since created the public repo `github.com/DoNotChoke/OpsPilot`.

## Decision
- **Source:** ArgoCD reads `https://github.com/DoNotChoke/OpsPilot.git` over HTTPS. The repo is public, so no repository credentials or deploy keys are stored in the cluster. No in-cluster git server.
- **Revision:** `make up` deploys the **current branch**. It refuses to run if the branch has unpushed commits or is not on `origin` (override: `ALLOW_UNPUSHED=1`), because ArgoCD would otherwise deploy something different from the working copy. On `main` this is plain GitOps; on a feature branch it lets a task be verified before review.
- **ArgoCD flavour:** `core-install.yaml` v3.6.7 (application-controller, repo-server, redis, applicationset-controller; no API server/UI/Dex), installed with kustomize and patched with requests/limits.
- **Profiles:** one root `Application` per profile, `root-<profile>`, pointing at the Helm chart `infra/argocd/apps` with `profile` and `revision` parameters. The chart renders the profile's child `Application`s from `values.yaml`. Profile inheritance (`agent` ⊃ `core`) lives in `infra/profiles.toml` (`includes`), so `make up PROFILE=agent` applies `root-core` and `root-agent`; `make down PROFILE=agent` deletes only `root-agent`.
- **Cleanup:** root and child Applications carry the `resources-finalizer.argocd.argoproj.io` finalizer, so deleting a root cascades to its children and their resources. Child apps sync automatically with `prune` and `selfHeal`.
- **Amended 2026-12-22 (P1-08):** the shop (`otel-demo`) has no automated sync; `make up` syncs it. With `selfHeal: false` ArgoCD still synced once per new commit and reverted the first injected fault.

## Consequences
- Every change must be committed **and pushed** before `make up` can deploy it; the feedback loop is commit → push → `make up` (ArgoCD is refreshed explicitly, so no wait for the 3-minute poll).
- Works offline only for already-synced state; a new sync needs GitHub.
- On EKS the same root Applications are used, pointing at `main` (or a release tag) instead of a feature branch. If the repo ever becomes private, add a read-only deploy key as an ArgoCD repository Secret (never committed).
- Without the API server there is no ArgoCD UI by default; use `kubectl get applications -n argocd` or `argocd admin dashboard` (local, on demand).

## Alternatives considered
1. **In-cluster git server** (soft-serve/gitea) fed by `git push` from `make up`: works offline and can deploy unpushed commits, but adds a component, a second remote and RAM for local use only.
2. **`argocd app create --local` / `--local` sync:** needs the API server, which ArgoCD core doesn't have.
3. **No ArgoCD locally (plain `helm install`):** simplest, but diverges from the GitOps design in PROJECT.md and P5-02 (CD with eval gate) depends on ArgoCD.
4. **ApplicationSet with a list/git generator per profile:** viable, but a Helm-rendered app-of-apps keeps the per-profile list readable in one `values.yaml` and is easy to test with `helm template`.
