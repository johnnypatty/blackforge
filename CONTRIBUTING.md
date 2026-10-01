# Contributing

BlackForge's catalog is generated from the official BlackArch tools page.
Do not hand-edit `src/blackforge/data/tools.json`.

```bash
python scripts/update_catalog.py
python scripts/update_arch_catalog.py --metadata tests/fixtures/arch_packages_v06.json --check
python -m pip install -e .
pytest
```

Keep package operations list-form (never `shell=True`). New health checks must
state exactly what they prove; a package or executable-file check must not be
described as a successful runtime test.

v0.6 package mutations must go through the source resolver, canonical Plan v2,
one confirmation, the shared package-state lock, and the transaction journal.
Do not add a direct pacman mutation to an alias, TUI action, preset, or
workspace adapter. The release-owned official-Arch additions are exactly the
reviewed 10+7 catalog; refresh the official metadata fixture and run the live
freshness check instead of hand-editing generated package facts.

## Community preset contributions

Start with the guided GitHub community-preset issue form. The issue remains the
unreviewed proposal and public discussion; release JSON is added only after a
maintainer accepts the set. Schema v2 presets must remain data-only and use
`blackarch:NAME` or `arch:REPOSITORY/NAME` references. The maintainer records a
semantic version, compatibility range, GitHub author, review fields, source PR,
and canonical integrity digest.

```bash
python scripts/validate_community.py
blackforge community validate path/to/preset.json
blackforge community compare network-observation path/to/preset.json
```

The canonical SHA-256 covers the preset content other than its own integrity
field. Do not add commands, hooks, remote installers, targets, or credentials.

## AUR-ready packaging

The intended AUR package maintainer is project owner @johnnypatty
(`126328003+johnnypatty@users.noreply.github.com`). A metadata change requires
fresh source and binary checksums plus regenerated `.SRCINFO`:

```bash
makepkg --printsrcinfo > .SRCINFO
namcap PKGBUILD
python scripts/check_packaging.py --version 0.6.0
```

Each directory under `packaging/aur` is designed to become a separate AUR Git
repository later. Do not publish or transfer ownership without the owner's
review. Keep the package-repository metadata under its included 0BSD license;
the installed BlackForge software remains MIT licensed.

## Reviewed refresh candidates

`.github/workflows/catalog-freshness.yml` runs weekly or by manual dispatch.
The read-only candidate job runs the guarded catalog updater, reconciles
maintenance membership, then refreshes at most 80 evidence names. It uploads
the diff report even when validation blocks publication. The publication job
has separate, narrow write permissions and revalidates the exact artifact
bytes before committing. It can create one bot-owned PR or fast-forward its
recognized generated branch; it does not force-push, merge, or release.

Review the report, especially removals and retired-tool references in curated
sources or community presets. A main-branch move, unknown branch commit,
missing ownership marker, or failed marker update needs human reconciliation.
GitHub may not trigger normal checks for a `GITHUB_TOKEN`-created PR; the
maintainer must approve/run the checks and verify they tested the exact
candidate commit before merging. Do not substitute an earlier green check.
