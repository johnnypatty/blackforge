# Security policy

BlackForge never launches catalog tools and never passes package names through
a shell. Package changes are delegated to `pacman` with an argument list.

In v0.6, installable references must resolve to the bundled BlackArch catalog
or the exact 17-entry reviewed official-Arch catalog. AUR, URLs, local
`PKGBUILD` paths, and package archives are metadata-only or rejected at every
CLI, Install Center, TUI, preset, community, and workspace ingress.

Every package mutation is bound to a canonical Plan v2 digest. The plan records
source-qualified intent, resolved packages, dependencies, conflicts,
replacements, removals, sizes, package files, trusted-signature policy,
snapshot policy, cache scope, exact normalized pacman argv, and a system-state
fingerprint. After confirmation, BlackForge acquires the stable system-wide
`/run/lock/blackforge/transaction.lock`, revalidates, journals durable phases,
and only then invokes pacman. Contention and drift fail closed before mutation.

Repository setup downloads BlackArch's official `strap.sh` over HTTPS, displays
its SHA-256 and first lines, verifies the SHA-1 currently published on
BlackArch's installation page, asks for confirmation, then invokes it directly
with `bash`. Use `--dry-run` if you only want to inspect it. If upstream changes
the script, BlackForge fails closed until the pinned checksum is reviewed.

Workspace manifests are strict data. Package references are source-qualified,
lock and SBOM paths must remain inside the workspace, writes are atomic, and a
failed package transaction does not replace existing artifacts. `workspace
apply` links schema-v2 artifact generations to the exact plan digest and
transaction. Schema-v1 manifests remain readable and require explicit,
hash-bound `workspace migrate`; they are never silently rewritten.

`doctor --fix` may repair only BlackForge-owned user-local cache, state, data,
and shell-completion paths. It rejects symbolic-link escapes and does not edit
pacman configuration, enable repositories, install packages, or write system
directories. Global `--dry-run` prevents repair writes.

Reviewed community presets are data-only schema-v2 documents with public review
provenance, compatibility metadata, and a canonical SHA-256 integrity value.
Preset comparison is read-only. Release data fails closed when its digest or
compatibility range does not validate.

Scheduled package checks ask pacman to resolve and download archives into an
isolated cache without installing or launching them. Downloadability is not a
runtime, exploit, hardware, service, or target-compatibility result.

Release publication checks exact asset names and SHA-256 values, emits a
CycloneDX artifact SBOM, and requests GitHub build-provenance attestations with
minimal job permissions. AUR recipes remain reviewable metadata and are not
published automatically.

Report vulnerabilities privately through GitHub's security-advisory feature.
Do not include live credentials, target data, or exploit output.
