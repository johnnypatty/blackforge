# BlackForge command reference

Use `blackforge help COMMAND` for argument values, defaults and examples.

## Global options



- `-h, --help` — show this help message and exit
- `--version` — show program's version number and exit
- `--catalog` — use a specific catalog JSON file
- `--json` — emit machine-readable JSON
- `--dry-run` — preview the command without changing packages or files
- `-y, --yes` — skip confirmation and pass --noconfirm to pacman
- `--no-color` — disable terminal color
- `--read-only` — reject commands that could change state

## help

show clear help for BlackForge or a specific command

- `-h, --help` — show this help message and exit
- `path` — Positional argument
- `--all` — print help for every canonical command and subcommand
- `--lang` — help language for the quick guide (English or Turkish)

## version

print the installed BlackForge version

- `-h, --help` — show this help message and exit

## setup

enable and initialize the official BlackArch repository

- `-h, --help` — show this help message and exit
- `setup_command` — readiness/setup scope (default: repository)
- `--strap-sha256` — approve one manually reviewed strap.sh by its exact SHA-256

## sync

refresh the catalog from blackarch.org

- `-h, --help` — show this help message and exit
- `--url` — HTTPS catalog URL
- `--output` — write to this path instead of the user cache
- `--diff` — show catalog changes without writing
- `--check` — exit 1 when catalog metadata changed
- `--approve-removals` — record why an exceptional catalog shrink was reviewed

## list

list catalog tools

- `-h, --help` — show this help message and exit
- `--category` — filter by one exact category
- `--source` — select BlackArch, curated official Arch, or both
- `--limit` — maximum rows to show (default: 100)

## names

print package or category names for scripts and shell completion

- `-h, --help` — show this help message and exit
- `--prefix` — keep names with this prefix
- `--category` — print names from one exact category
- `--categories` — print category names instead of package names

## search

search names, descriptions, and categories

- `-h, --help` — show this help message and exit
- `query` — zero or more search terms
- `--category` — restrict results to one category
- `--source` — select BlackArch, curated official Arch, or both
- `--installed` — Positional argument
- `--available` — Positional argument
- `--maintenance` — filter historical upstream activity status (not observation freshness)
- `--limit` — maximum matches to show (default: 50)

## show

show detailed package, source, and maintenance information

- `-h, --help` — show this help message and exit
- `name` — package name, optionally source-qualified

## categories

list categories and package counts

- `-h, --help` — show this help message and exit
- `--source` — select BlackArch, curated official Arch, or both

## doctor

check the host and repair safe user-local state

- `-h, --help` — show this help message and exit
- `--fix` — apply only the displayed user-local repairs
- `--install-completions` — include user-local bash, zsh, and fish completion files

## status

check repository/install state

- `-h, --help` — show this help message and exit
- `names` — BlackArch package names to audit; alternatively use --all
- `--all` — audit every catalog entry
- `--executables` — for installed packages, verify declared /usr/bin files without executing them
- `--remote` — compare with the live official x86_64 repository database
- `--repo-db` — compare with a downloaded blackarch.db file
- `--output` — save the full JSON report

## install

install BlackArch or curated official Arch packages

- `-h, --help` — show this help message and exit
- `names` — package names or source-qualified references such as arch:nmap
- `--category` — install all tools in a category
- `--profile` — install packages stored in a profile
- `--retries` — maximum retries for recognized network/download failures
- `--setup-repo` — enable the official BlackArch repository first when needed
- `--snapshot` — create a Snapper snapshot immediately before installation
- `--stage-downloads` — download and verify packages before the final drift check
- `--snapshot-policy` — bind an explicit snapshot policy into the reviewed plan

## remove

remove installed packages

- `-h, --help` — show this help message and exit
- `names` — installed package names or source-qualified references
- `--purge` — also remove now-unused dependencies and config backups (-Rns)
- `--snapshot-policy` — bind an explicit snapshot policy into the reviewed plan

## upgrade

upgrade the system or selected packages

- `-h, --help` — show this help message and exit
- `names` — optional package names; omit them for a full Arch system upgrade
- `--snapshot` — create a Snapper snapshot immediately before upgrading

## update

update packages, repositories, catalog metadata, or BlackForge

- `-h, --help` — show this help message and exit

## update packages

upgrade packages using already synchronized databases

- `-h, --help` — show this help message and exit
- `names` — Positional argument
- `--snapshot-policy` — Positional argument

## update repositories

separately confirm and record a pacman database refresh

- `-h, --help` — show this help message and exit

## update catalog

refresh BlackForge website/tool metadata only

- `-h, --help` — show this help message and exit
- `--url` — Positional argument
- `--output` — Positional argument
- `--diff` — show catalog changes without writing
- `--check` — exit 1 when catalog metadata changed
- `--approve-removals` — record why an exceptional catalog shrink was reviewed

## update app

check or update BlackForge

- `-h, --help` — show this help message and exit
- `--check` — check only (also the default)
- `--apply` — verify and install an available release
- `--rollback` — select the previous verified user installation; preview with --dry-run

## repo

inspect or enable the official BlackArch repository

- `-h, --help` — show this help message and exit

## repo status

show whether [blackarch] is configured

- `-h, --help` — show this help message and exit

## repo enable

download, verify, inspect, and run the official strap.sh

- `-h, --help` — show this help message and exit
- `--strap-sha256` — approve one manually reviewed strap.sh by its exact SHA-256

## profile

create or apply reproducible package profiles

- `-h, --help` — show this help message and exit

## profile create

validate and save a reusable package list

- `-h, --help` — show this help message and exit
- `path` — destination JSON file
- `packages` — BlackArch or curated official Arch package references
- `--name` — friendly profile name

## profile show

validate and display a saved profile

- `-h, --help` — show this help message and exit
- `path` — profile JSON file

## profile apply

plan, confirm, and install a saved profile

- `-h, --help` — show this help message and exit
- `path` — profile JSON file

## export

export the catalog as JSON or CSV

- `-h, --help` — show this help message and exit
- `path` — destination file
- `--format` — output format (default: json)

## completion

print a bash, zsh, or fish completion script

- `-h, --help` — show this help message and exit
- `shell` — Positional argument

## interactive

open a guided terminal menu

- `-h, --help` — show this help message and exit

## tui

open the full-screen searchable terminal interface

- `-h, --help` — show this help message and exit

## plan

preview dependencies, sizes, conflicts, and the exact pacman operation

- `-h, --help` — show this help message and exit

## plan install

preview a package install without changing the system

- `-h, --help` — show this help message and exit
- `names` — package names or source-qualified references; omit them only for a full-system upgrade plan

## plan remove

preview a package remove without changing the system

- `-h, --help` — show this help message and exit
- `names` — package names or source-qualified references; omit them only for a full-system upgrade plan
- `--purge` — preview pacman -Rns instead of conservative -R

## plan upgrade

preview a package upgrade without changing the system

- `-h, --help` — show this help message and exit
- `names` — package names or source-qualified references; omit them only for a full-system upgrade plan

## history

inspect recorded package transactions and create safe undo plans

- `-h, --help` — show this help message and exit

## history list

list recent transactions

- `-h, --help` — show this help message and exit
- `--limit` — maximum records to show (default: 25)

## history show

show one transaction

- `-h, --help` — show this help message and exit
- `transaction_id` — recorded transaction ID

## history undo

plan or apply the safest available inverse operation

- `-h, --help` — show this help message and exit
- `transaction_id` — recorded transaction ID
- `--apply` — apply only a complete, exact, state-checked inverse

## resume

inspect or resume a retryable failed package transaction

- `-h, --help` — show this help message and exit
- `transaction_id` — specific transaction ID (default: newest failed transaction)
- `--apply` — resume when the recorded failure and retry limit permit it

## mirror

list, test, recommend, or safely select BlackArch mirrors

- `-h, --help` — show this help message and exit

## mirror list

list configured mirrors

- `-h, --help` — show this help message and exit
- `--path` — alternate mirror-list path

## mirror test

measure HTTPS mirrors

- `-h, --help` — show this help message and exit
- `--path` — alternate mirror-list path
- `--timeout` — per-request timeout in seconds (default: 5)

## mirror recommend

show the best responsive HTTPS mirror

- `-h, --help` — show this help message and exit
- `--path` — alternate mirror-list path

## mirror apply

select one mirror after creating an atomic backup

- `-h, --help` — show this help message and exit
- `url` — exact HTTPS URL already present in the list
- `--path` — alternate mirror-list path

## updates

check or show BlackArch catalog changes

- `-h, --help` — show this help message and exit

## updates check

compare the bundled catalog with the live official catalog

- `-h, --help` — show this help message and exit
- `--url` — HTTPS catalog URL to compare

## updates show

show the last saved change report

- `-h, --help` — show this help message and exit

## self-update

check for or securely apply a BlackForge release

- `-h, --help` — show this help message and exit
- `--check` — check only (also the default)
- `--apply` — verify and install an available release
- `--rollback` — select the previous verified user installation; preview with --dry-run

## env

export or safely reproduce an Arch security-tool environment

- `-h, --help` — show this help message and exit

## env export

record explicitly installed security packages

- `-h, --help` — show this help message and exit
- `path` — destination JSON manifest

## env import

validate and plan an exported environment

- `-h, --help` — show this help message and exit
- `path` — environment JSON manifest
- `--apply` — apply the reviewed plan; import is plan-only by default
- `--allow-newer` — accept current signed rolling-repository versions

## maintenance

browse Recently maintained and Needs attention tool groups

- `-h, --help` — show this help message and exit

## maintenance summary

show maintenance-evidence counts

- `-h, --help` — show this help message and exit
- `--stale-years` — activity cutoff in years (default: 3)

## maintenance list

list tools by maintenance group or evidence status

- `-h, --help` — show this help message and exit
- `--group` — top-level group (default: attention)
- `--status` — filter by historical activity status (not observation freshness)
- `--stale-years` — activity cutoff in years (default: 3)
- `--limit` — maximum rows to show (default: 100)

## collection

browse and apply reviewed security-tool collections

- `-h, --help` — show this help message and exit

## collection list

list built-in collections

- `-h, --help` — show this help message and exit

## collection show

show one collection

- `-h, --help` — show this help message and exit
- `name` — built-in collection ID

## collection apply

plan or install one built-in collection

- `-h, --help` — show this help message and exit
- `name` — built-in collection ID
- `--apply` — install after review; plan-only by default
- `--snapshot` — create a Snapper snapshot immediately before installation

## audit

audit outdated, vulnerable, unavailable, and keyring states

- `-h, --help` — show this help message and exit
- `--output` — save the complete JSON report

## lock

create version locks, compare drift, or export an SBOM

- `-h, --help` — show this help message and exit

## lock create

record exact installed versions

- `-h, --help` — show this help message and exit
- `path` — destination lockfile
- `names` — security packages (default: all recognized installed tools)

## lock compare

compare this machine with a lockfile

- `-h, --help` — show this help message and exit
- `path` — lockfile to compare

## lock sbom

export CycloneDX or SPDX JSON from a lockfile

- `-h, --help` — show this help message and exit
- `path` — source lockfile
- `output` — destination SBOM JSON
- `--format` — Positional argument

## snapshot

detect Snapper, create snapshots, or plan cache-based rollback

- `-h, --help` — show this help message and exit

## snapshot status

check Btrfs and Snapper readiness

- `-h, --help` — show this help message and exit

## snapshot create

plan or create one Snapper snapshot

- `-h, --help` — show this help message and exit
- `--description` — Positional argument
- `--apply` — create the snapshot; plan-only by default

## snapshot rollback-plan

find exact versions in pacman's cache

- `-h, --help` — show this help message and exit
- `lockfile` — BlackForge lockfile with desired versions
- `--cache` — Positional argument

## community

browse, validate, and apply reviewed data-only community presets

- `-h, --help` — show this help message and exit

## community list

list release-reviewed community presets

- `-h, --help` — show this help message and exit

## community show

show one reviewed preset

- `-h, --help` — show this help message and exit
- `name` — Positional argument

## community validate

validate a local preset without installing it

- `-h, --help` — show this help message and exit
- `path` — Positional argument

## community compare

compare two bundled IDs or local preset files

- `-h, --help` — show this help message and exit
- `left` — Positional argument
- `right` — Positional argument

## community apply

plan or install a reviewed preset

- `-h, --help` — show this help message and exit
- `name` — Positional argument
- `--apply` — install after review; plan-only by default
- `--snapshot` — create a Snapper snapshot before installation

## aur

opt in to read-only AUR metadata discovery

- `-h, --help` — show this help message and exit
- `--enable-aur` — acknowledge that AUR content is unsupported and user-submitted

## aur search

search metadata; never download or execute PKGBUILDs

- `-h, --help` — show this help message and exit
- `query` — Positional argument
- `--limit` — Positional argument

## aur info

show metadata for one exact AUR package

- `-h, --help` — show this help message and exit
- `name` — Positional argument

## dashboard

build a portable HTML maintenance dashboard

- `-h, --help` — show this help message and exit

## dashboard build

write a script-free HTML report

- `-h, --help` — show this help message and exit
- `path` — Positional argument
- `--record` — append this observation to local history
- `--history` — alternate JSON history path

## integration

generate systemd files or PackageKit-compatible status JSON

- `-h, --help` — show this help message and exit

## integration systemd

generate an optional disabled user timer

- `-h, --help` — show this help message and exit
- `path` — destination directory

## integration packagekit

emit PackageKit-style package IDs and status values

- `-h, --help` — show this help message and exit

## workspace

create, plan, apply, and verify reproducible tool workspaces

- `-h, --help` — show this help message and exit

## workspace create

create a data-only workspace manifest

- `-h, --help` — show this help message and exit
- `path` — Positional argument
- `packages` — Positional argument
- `--preset` — reviewed community preset ID
- `--snapshot-policy` — Positional argument
- `--force` — Positional argument

## workspace show

validate and show a workspace manifest

- `-h, --help` — show this help message and exit
- `path` — Positional argument

## workspace plan

show the non-mutating installation plan

- `-h, --help` — show this help message and exit
- `path` — Positional argument

## workspace verify

compare the saved lock with installed packages

- `-h, --help` — show this help message and exit
- `path` — Positional argument

## workspace apply

install a workspace and write its lock and SBOM

- `-h, --help` — show this help message and exit
- `path` — Positional argument
- `--apply` — install after review; plan-only by default

## workspace migrate

preview and explicitly migrate a schema-v1 workspace

- `-h, --help` — show this help message and exit
- `path` — Positional argument

## system

identify the host and available BlackForge capabilities

- `-h, --help` — show this help message and exit

## compatibility

compare packages with a target distro

- `-h, --help` — show this help message and exit
- `references` — source-qualified workspace references
- `--distro` — target distribution ID (default: this host)

## passport

export and compare portable workspace inventories

- `-h, --help` — show this help message and exit

## passport export

export package identities without paths or credentials

- `-h, --help` — show this help message and exit
- `workspace` — Positional argument
- `--output` — create a new file (default: print JSON)

## passport check

inspect an inventory using reviewed mappings and local APT or DNF5 caches

- `-h, --help` — show this help message and exit
- `input` — Positional argument
- `--distro` — target distribution ID (default: this host)

## passport diff

compare two inventories offline

- `-h, --help` — show this help message and exit
- `before` — original passport file or workspace
- `after` — updated passport file or workspace
