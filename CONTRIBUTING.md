# Contributing

BlackForge's catalog is generated from the official BlackArch tools page.
Do not hand-edit `src/blackforge/data/tools.json`.

```bash
python scripts/update_catalog.py
python -m pip install -e .
pytest
```

Keep package operations list-form (never `shell=True`). New health checks must
state exactly what they prove; a package or executable-file check must not be
described as a successful runtime test.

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
python scripts/check_packaging.py --version 0.5.0
```

Each directory under `packaging/aur` is designed to become a separate AUR Git
repository later. Do not publish or transfer ownership without the owner's
review. Keep the package-repository metadata under its included 0BSD license;
the installed BlackForge software remains MIT licensed.
