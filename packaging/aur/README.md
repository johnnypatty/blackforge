# AUR-ready BlackForge packages

These source trees are prepared for a later AUR publication by project owner
and package maintainer [@johnnypatty](https://github.com/johnnypatty).

- `blackforge` builds the tagged Python source release with Arch tooling.
- `blackforge-bin` verifies and repackages the native `any` package published
  with the matching GitHub release.

Neither recipe changes pacman configuration, enables a systemd unit, runs a
security tool, or contains an `.install` hook. The checked-in `.SRCINFO` files
must be regenerated with `makepkg --printsrcinfo` after any metadata change.
The packaging-repository files carry a 0BSD license; the installed BlackForge
software remains MIT licensed.

Before later publication, build both recipes in a clean Arch environment, run
`namcap` on each recipe and package, verify the GitHub provenance attestations,
and publish each directory to its own AUR `master` branch. Actual AUR upload and
SSH credential handling are deliberately outside the v0.5 repository release.
