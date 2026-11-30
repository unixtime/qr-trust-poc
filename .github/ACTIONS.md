# GitHub Actions runtime pins

The JavaScript actions in both workflows are pinned to full commits. The
following releases were checked on 2026-09-09; each pinned `action.yml` declares
`runs.using: node24`.

| Action | Release | Commit |
| --- | --- | --- |
| actions/checkout | [v7.0.1](https://github.com/actions/checkout/releases/tag/v7.0.1) | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| actions/setup-node | [v7.0.0](https://github.com/actions/setup-node/releases/tag/v7.0.0) | `820762786026740c76f36085b0efc47a31fe5020` |
| actions/setup-python | [v7.0.0](https://github.com/actions/setup-python/releases/tag/v7.0.0) | `5fda3b95a4ea91299a34e894583c3862153e4b97` |
| actions/upload-artifact | [v7.0.1](https://github.com/actions/upload-artifact/releases/tag/v7.0.1) | `043fb46d1a93c77aae656e7c1c64a875d1fc6a0a` |
| astral-sh/setup-uv | [v10.0.1](https://github.com/astral-sh/setup-uv/releases/tag/v10.0.1) | `20cfd1bf945f4377ade1205e4dbc17946fc9a30d` |

## Runtime and behavior boundaries

The action runtime is separate from the language version installed by an action.
Application Node remains **26** and Python remains **3.12**. This change neither
installs nor changes Java. The selected actions require a Node-24-capable runner;
checkout, setup-node, and setup-python document runner **2.327.1** as the minimum.
Checkout additionally documents **2.329.0** for authenticated Git commands from
Docker container actions. These workflows use GitHub-hosted Ubuntu/macOS runners,
including the existing Swift job container; container compatibility still needs
the hosted workflow result.

The following inputs preserve the earlier workflow choices across changed
upstream defaults:

- `package-manager-cache: false` disables setup-node's new automatic detection.
  Jobs with explicit `cache: npm` retain their declared cache and lock paths;
  the dependency-audit job remains without a package-manager cache.
- `prune-cache: true` retains setup-uv's earlier cache-pruning default.
- `download-from-astral-mirror: false` keeps uv downloads on GitHub Releases.

The uv **tool version** is still selected by the action's existing
required-version/latest policy. An immutable action pin does not make that
download, hosted runner images, or unpinned system tools reproducible. Changing
those policies is separate work.

The upload steps retain zipped artifacts and their existing names, paths, and
failure conditions. No upload uses the new unarchived mode. Checkout's newer
fork-checkout restriction requires no opt-in here: neither workflow uses
`pull_request_target` or `workflow_run`. No permission or event trigger is widened.

## Updating and validating

Resolve a release to its full commit in the upstream repository, inspect that
commit's `action.yml` and migration notes, and update every use in both workflows.
Keep the release comment synchronized with the commit. A pin prevents a moving
tag from silently changing the action; it is not a security audit of its code.

Check parsed workflow structure, all configured inputs, runtime declarations,
and default changes. Preserve existing job commands, triggers, permissions,
language versions, caches, and artifact behavior unless a separate change is
explicitly intended. Do not add Node-runtime override environment variables to
hide a stale action reference.

The GitLab port executes shell jobs, not these JavaScript actions. A green
private review-mirror pipeline alone cannot prove the migrated actions run on
GitHub. After authorized delivery, require the hosted CI result, exercise the
failure-only artifact path in an approved test, and separately run the manual
Native iOS Smoke workflow. Local YAML checks are not substitutes for those runs.
