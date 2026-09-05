from __future__ import annotations

import argparse
import csv
import io
import platform
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .audit import SecurityAuditError, audit_host
from .aur import AurError, aur_info, search_aur
from .backend import (
    BackendError,
    PacmanBackend,
    validate_package_names,
)
from .catalog import (
    CATALOG_URL,
    Catalog,
    CatalogError,
    bundled_catalog,
    default_cache_path,
    download_catalog,
    load_catalog,
    resolve_names,
)
from .catalog_updates import refresh_catalog
from .commands import CliUsageError
from .community import (
    CommunityPresetError,
    bundled_community_presets,
    compare_community_presets,
    read_community_preset,
    resolve_community_operand,
    resolve_community_preset,
)
from .completion import script as completion_script
from .dashboard import DashboardError, build_dashboard
from .doctor import (
    DoctorRepairError,
    apply_doctor_repairs,
    doctor_repair_plan,
)
from .environment import (
    EnvironmentFileError,
    PackageRef,
    create_environment,
    export_environment,
    plan_environment_import,
    read_environment,
)
from .health import audit_repository_snapshot, audit_tools
from .history import HistoryError, HistoryStore, make_history_record, plan_undo
from .install_center import (
    InstallCandidate,
    InstallCenterController,
    InstallCenterServices,
    ReadinessReport,
    SetupAction,
    SetupOutcome,
    probe_readiness,
)
from .integrations import packagekit_status, write_systemd_units
from .lockfiles import (
    LockfileError,
    compare_lock,
    create_lock,
    read_lock,
    sbom_from_lock,
    write_lock,
)
from .maintenance import (
    MaintenanceError,
    load_bundled_maintenance,
    observation_freshness,
)
from .mirrors import (
    DEFAULT_MIRRORLIST,
    MirrorError,
    apply_mirror,
    list_mirrors,
    recommend_mirror,
    test_mirrors,
)
from .models import Tool
from .operations import (
    OperationOptions,
    PackageStateLock,
    execute_operation,
    prepare_operation,
    render_confirmation,
)
from .output import command_preview, emit_json, error, table
from .planner import PlannerError, plan_install, plan_remove, plan_upgrade
from .presets import PresetError, list_presets, resolve_preset, resolve_preset_packages
from .profile import ProfileError, read_profile, write_profile
from .repository import (
    REPOSITORY_DB_URL,
    RepositoryError,
    download_repository_database,
    read_repository_database,
)
from .self_update import SelfUpdateError, apply_release, check_latest
from .snapshots import (
    SnapshotError,
    create_snapshot,
    pacman_cache_rollback_plan,
    snapshot_status,
)
from .sources import (
    ArchTool,
    InstallReferenceResolver,
    InstallSource,
    SourceError,
    SourceQualifiedReference,
    bundled_arch_catalog,
    is_curated_arch_tool,
    list_arch_tools,
    resolve_arch_tool,
)
from .storage import atomic_write_json, atomic_write_json_durable, atomic_write_text
from .transactions import TransactionError, TransactionJournal
from .tui import TuiError, TuiMetadata, run_install_center
from .updates import UpdateError, compare_catalogs, read_report, save_report
from .workspaces import (
    WORKSPACE_FILENAME,
    WorkspaceApplyServices,
    WorkspaceError,
    apply_workspace,
    apply_workspace_migration,
    build_workspace_manifest,
    create_workspace,
    plan_workspace_migration,
    read_workspace,
    workspace_artifact_path,
    workspace_targets,
    write_workspace_lock,
    write_workspace_sbom,
)


def _positive_int(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if result < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return result


def _retry_count(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if not 0 <= result <= 9:
        raise argparse.ArgumentTypeError("must be between 0 and 9")
    return result


class _BlackForgeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliUsageError(message=message, usage=self.format_usage())


class _BlackForgeRootParser(_BlackForgeArgumentParser):
    def format_help(self) -> str:
        return (
            "usage: blackforge [GLOBAL OPTIONS] COMMAND ...\n\n"
            "Safely discover, review, install, and manage Arch security tools.\n\n"
            "commands:\n"
            "  setup      check readiness and perform separately confirmed setup\n"
            "  search     discover reviewed packages and metadata\n"
            "  show       inspect one source-qualified package\n"
            "  install    review and install signed packages\n"
            "  remove     review and remove installed packages\n"
            "  update     update packages, repositories, catalog, or BlackForge\n"
            "  status     inspect system, package, maintenance, or security state\n"
            "  workspace  create and apply reproducible tool workspaces\n"
            "  history    inspect transactions and recovery guidance\n"
            "  tui        open the guided full-screen Install Center\n\n"
            "global options:\n"
            "  -h, --help  show help   --version  show version   --json  JSON output\n"
            "  --dry-run   validate and preview without writes   -y, --yes  confirm\n"
            "  --catalog PATH  use a catalog file   --no-color  disable color\n\n"
            "Use `blackforge COMMAND --help` for command options and examples.\n"
        )


def _parser() -> argparse.ArgumentParser:
    parser = _BlackForgeRootParser(
        prog="blackforge",
        description="Navigate and manage the official BlackArch tool repository.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Start here:\n"
            "  blackforge help install\n"
            '  blackforge search "network mapper"\n'
            "  blackforge --dry-run install amass\n"
            "  blackforge doctor\n\n"
            "Security tools must only be used on systems you own or are authorized to test."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument("--catalog", type=Path, help="use a specific catalog JSON file")
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="preview the command without changing packages or files",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="skip confirmation and pass --noconfirm to pacman",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable terminal color",
    )
    commands = parser.add_subparsers(
        dest="command",
        metavar="COMMAND",
        parser_class=_BlackForgeArgumentParser,
    )

    help_command = commands.add_parser(
        "help",
        help="show clear help for BlackForge or a specific command",
        description=(
            "Show command-specific usage, options, safety notes, and examples.\n\n"
            "Examples:\n"
            "  blackforge help install\n"
            "  blackforge help profile create\n"
            "  blackforge help --all"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    help_command.add_argument("path", nargs="*", metavar="COMMAND")
    help_command.add_argument(
        "--all",
        action="store_true",
        help="print help for every canonical command and subcommand",
    )
    help_command.add_argument(
        "--lang",
        choices=("en", "tr"),
        default="en",
        help="help language for the quick guide (English or Turkish)",
    )
    commands.add_parser("version", help="print the installed BlackForge version")

    setup = commands.add_parser(
        "setup",
        help="enable and initialize the official BlackArch repository",
    )
    setup.add_argument(
        "setup_command",
        nargs="?",
        choices=("check", "repair", "repository", "completions"),
        help="readiness/setup scope (default: repository)",
    )
    setup.add_argument(
        "--strap-sha256",
        metavar="SHA256",
        help="approve one manually reviewed strap.sh by its exact SHA-256",
    )

    sync = commands.add_parser(
        "sync",
        aliases=["update-catalog"],
        help="refresh the catalog from blackarch.org",
    )
    sync.add_argument("--url", default=CATALOG_URL, help="HTTPS catalog URL")
    sync.add_argument(
        "--output",
        type=Path,
        help="write to this path instead of the user cache",
    )
    sync_mode = sync.add_mutually_exclusive_group()
    sync_mode.add_argument("--diff", action="store_true", help="show catalog changes without writing")
    sync_mode.add_argument("--check", action="store_true", help="exit 1 when catalog metadata changed")
    sync.add_argument(
        "--approve-removals",
        metavar="REASON",
        help="record why an exceptional catalog shrink was reviewed",
    )

    listing = commands.add_parser("list", help="list catalog tools")
    listing.add_argument("--category", help="filter by one exact category")
    listing.add_argument(
        "--source",
        choices=("all", "blackarch", "arch"),
        default="all",
        help="select BlackArch, curated official Arch, or both",
    )
    listing.add_argument(
        "--limit",
        type=_positive_int,
        default=100,
        help="maximum rows to show (default: 100)",
    )

    names = commands.add_parser(
        "names",
        help="print package or category names for scripts and shell completion",
    )
    names.add_argument("--prefix", default="", help="keep names with this prefix")
    names.add_argument("--category", help="print names from one exact category")
    names.add_argument(
        "--categories",
        action="store_true",
        help="print category names instead of package names",
    )

    search = commands.add_parser(
        "search", help="search names, descriptions, and categories"
    )
    search.add_argument("query", nargs="*", help="zero or more search terms")
    search.add_argument("--category", help="restrict results to one category")
    search.add_argument(
        "--source",
        choices=("all", "blackarch", "arch", "official-arch", "aur-metadata"),
        default="all",
        help="select BlackArch, curated official Arch, or both",
    )
    search.add_argument(
        "--installed",
        choices=("all", "yes", "no", "unknown"),
        default="all",
    )
    search.add_argument(
        "--available",
        choices=("all", "yes", "no", "unknown"),
        default="all",
    )
    search.add_argument(
        "--maintenance",
        choices=("all", "current", "stale", "archived", "unknown"),
        default="all",
        help="filter historical upstream activity status (not observation freshness)",
    )
    search.add_argument(
        "--limit",
        type=_positive_int,
        default=50,
        help="maximum matches to show (default: 50)",
    )

    show = commands.add_parser(
        "show",
        aliases=["info"],
        help="show detailed package, source, and maintenance information",
    )
    show.add_argument("name", help="package name, optionally source-qualified")

    categories = commands.add_parser(
        "categories", help="list categories and package counts"
    )
    categories.add_argument(
        "--source",
        choices=("all", "blackarch", "arch"),
        default="all",
        help="select BlackArch, curated official Arch, or both",
    )
    doctor = commands.add_parser(
        "doctor", help="check the host and repair safe user-local state"
    )
    doctor.add_argument(
        "--fix",
        action="store_true",
        help="apply only the displayed user-local repairs",
    )
    doctor.add_argument(
        "--install-completions",
        action="store_true",
        help="include user-local bash, zsh, and fish completion files",
    )

    status = commands.add_parser(
        "status",
        aliases=["check"],
        help="check repository/install state",
    )
    status.add_argument(
        "names",
        nargs="*",
        help="BlackArch package names to audit; alternatively use --all",
    )
    status.add_argument("--all", action="store_true", help="audit every catalog entry")
    status.add_argument(
        "--executables",
        action="store_true",
        help="for installed packages, verify declared /usr/bin files without executing them",
    )
    status_source = status.add_mutually_exclusive_group()
    status_source.add_argument(
        "--remote",
        action="store_true",
        help="compare with the live official x86_64 repository database",
    )
    status_source.add_argument(
        "--repo-db",
        type=Path,
        help="compare with a downloaded blackarch.db file",
    )
    status.add_argument("--output", type=Path, help="save the full JSON report")

    install = commands.add_parser(
        "install",
        aliases=["get", "add"],
        help="install BlackArch or curated official Arch packages",
        description=(
            "Resolve reviewed package names, show the exact pacman transaction, "
            "then install after confirmation.\n\n"
            "Examples:\n"
            "  blackforge --dry-run install amass\n"
            "  blackforge install arch:nmap\n"
            "  blackforge -y install --setup-repo amass"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    install.add_argument(
        "names",
        nargs="*",
        help="package names or source-qualified references such as arch:nmap",
    )
    install.add_argument("--category", help="install all tools in a category")
    install.add_argument(
        "--profile", type=Path, help="install packages stored in a profile"
    )
    install.add_argument(
        "--retries",
        type=_retry_count,
        default=2,
        help="maximum retries for recognized network/download failures",
    )
    install.add_argument(
        "--setup-repo",
        action="store_true",
        help="enable the official BlackArch repository first when needed",
    )
    install.add_argument(
        "--snapshot",
        action="store_true",
        help="create a Snapper snapshot immediately before installation",
    )
    install.add_argument(
        "--stage-downloads",
        action="store_true",
        help="download and verify packages before the final drift check",
    )
    install.add_argument(
        "--snapshot-policy",
        choices=("off", "optional", "required"),
        default=None,
        help="bind an explicit snapshot policy into the reviewed plan",
    )

    remove = commands.add_parser(
        "remove",
        aliases=["rm", "uninstall"],
        help="remove installed packages",
    )
    remove.add_argument(
        "names",
        nargs="+",
        help="installed package names or source-qualified references",
    )
    remove.add_argument(
        "--purge",
        action="store_true",
        help="also remove now-unused dependencies and config backups (-Rns)",
    )
    remove.add_argument(
        "--snapshot-policy",
        choices=("off", "optional", "required"),
        default="off",
        help="bind an explicit snapshot policy into the reviewed plan",
    )

    upgrade = commands.add_parser(
        "upgrade", help="upgrade the system or selected packages"
    )
    upgrade.add_argument(
        "names",
        nargs="*",
        help="optional package names; omit them for a full Arch system upgrade",
    )
    upgrade.add_argument(
        "--snapshot",
        action="store_true",
        help="create a Snapper snapshot immediately before upgrading",
    )

    update = commands.add_parser(
        "update",
        help="update packages, repositories, catalog metadata, or BlackForge",
    )
    update_commands = update.add_subparsers(dest="update_command", required=True)
    update_packages = update_commands.add_parser(
        "packages", help="upgrade packages using already synchronized databases"
    )
    update_packages.add_argument("names", nargs="*")
    update_packages.add_argument(
        "--snapshot-policy",
        choices=("off", "optional", "required"),
        default="off",
    )
    update_commands.add_parser(
        "repositories",
        help="separately confirm and record a pacman database refresh",
    )
    update_catalog = update_commands.add_parser(
        "catalog", help="refresh BlackForge website/tool metadata only"
    )
    update_catalog.add_argument("--url", default=CATALOG_URL)
    update_catalog.add_argument("--output", type=Path)
    update_catalog_mode = update_catalog.add_mutually_exclusive_group()
    update_catalog_mode.add_argument(
        "--diff", action="store_true", help="show catalog changes without writing"
    )
    update_catalog_mode.add_argument(
        "--check", action="store_true", help="exit 1 when catalog metadata changed"
    )
    update_catalog.add_argument(
        "--approve-removals",
        metavar="REASON",
        help="record why an exceptional catalog shrink was reviewed",
    )
    update_app = update_commands.add_parser("app", help="check or update BlackForge")
    update_app.add_argument("--apply", action="store_true")

    repo = commands.add_parser(
        "repo", help="inspect or enable the official BlackArch repository"
    )
    repo_commands = repo.add_subparsers(dest="repo_command", required=True)
    repo_commands.add_parser("status", help="show whether [blackarch] is configured")
    repo_enable = repo_commands.add_parser(
        "enable",
        help="download, verify, inspect, and run the official strap.sh",
    )
    repo_enable.add_argument(
        "--strap-sha256",
        metavar="SHA256",
        help="approve one manually reviewed strap.sh by its exact SHA-256",
    )

    profile = commands.add_parser(
        "profile", help="create or apply reproducible package profiles"
    )
    profile_commands = profile.add_subparsers(dest="profile_command", required=True)
    profile_create = profile_commands.add_parser(
        "create",
        help="validate and save a reusable package list",
    )
    profile_create.add_argument("path", type=Path, help="destination JSON file")
    profile_create.add_argument(
        "packages",
        nargs="+",
        help="BlackArch or curated official Arch package references",
    )
    profile_create.add_argument("--name", help="friendly profile name")
    profile_show = profile_commands.add_parser(
        "show",
        help="validate and display a saved profile",
    )
    profile_show.add_argument("path", type=Path, help="profile JSON file")
    profile_apply = profile_commands.add_parser(
        "apply",
        help="plan, confirm, and install a saved profile",
    )
    profile_apply.add_argument("path", type=Path, help="profile JSON file")

    export = commands.add_parser("export", help="export the catalog as JSON or CSV")
    export.add_argument("path", type=Path, help="destination file")
    export.add_argument(
        "--format",
        choices=("json", "csv"),
        default="json",
        help="output format (default: json)",
    )

    completion = commands.add_parser(
        "completion",
        help="print a bash, zsh, or fish completion script",
    )
    completion.add_argument("shell", choices=("bash", "zsh", "fish"))

    commands.add_parser("interactive", help="open a guided terminal menu")
    commands.add_parser(
        "tui",
        help="open the full-screen searchable terminal interface",
        description=(
            "Browse, filter, inspect, and select tools in a full-screen Linux terminal.\n"
            "Keys: arrows/j/k move, / searches, space selects, i shows details,\n"
            "Enter continues with a safe install preview, and q quits."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    plan = commands.add_parser(
        "plan",
        help="preview dependencies, sizes, conflicts, and the exact pacman operation",
    )
    plan_commands = plan.add_subparsers(dest="plan_command", required=True)
    for action in ("install", "remove", "upgrade"):
        action_parser = plan_commands.add_parser(
            action,
            help=f"preview a package {action} without changing the system",
        )
        action_parser.add_argument(
            "names",
            nargs="*" if action == "upgrade" else "+",
            help=(
                "package names or source-qualified references; omit them only "
                "for a full-system upgrade plan"
            ),
        )
        if action == "remove":
            action_parser.add_argument(
                "--purge",
                action="store_true",
                help="preview pacman -Rns instead of conservative -R",
            )

    history = commands.add_parser(
        "history",
        help="inspect recorded package transactions and create safe undo plans",
    )
    history_commands = history.add_subparsers(dest="history_command", required=True)
    history_list = history_commands.add_parser("list", help="list recent transactions")
    history_list.add_argument(
        "--limit",
        type=_positive_int,
        default=25,
        help="maximum records to show (default: 25)",
    )
    history_show = history_commands.add_parser("show", help="show one transaction")
    history_show.add_argument("transaction_id", help="recorded transaction ID")
    history_undo = history_commands.add_parser(
        "undo",
        help="plan or apply the safest available inverse operation",
    )
    history_undo.add_argument("transaction_id", help="recorded transaction ID")
    history_undo.add_argument(
        "--apply",
        action="store_true",
        help="apply only a complete, exact, state-checked inverse",
    )

    resume = commands.add_parser(
        "resume",
        help="inspect or resume a retryable failed package transaction",
    )
    resume.add_argument(
        "transaction_id",
        nargs="?",
        help="specific transaction ID (default: newest failed transaction)",
    )
    resume.add_argument(
        "--apply",
        action="store_true",
        help="resume when the recorded failure and retry limit permit it",
    )

    mirror = commands.add_parser(
        "mirror",
        help="list, test, recommend, or safely select BlackArch mirrors",
    )
    mirror_commands = mirror.add_subparsers(dest="mirror_command", required=True)
    mirror_list = mirror_commands.add_parser("list", help="list configured mirrors")
    mirror_list.add_argument("--path", type=Path, help="alternate mirror-list path")
    mirror_test = mirror_commands.add_parser("test", help="measure HTTPS mirrors")
    mirror_test.add_argument("--path", type=Path, help="alternate mirror-list path")
    mirror_test.add_argument(
        "--timeout",
        type=_positive_int,
        default=5,
        help="per-request timeout in seconds (default: 5)",
    )
    mirror_recommend = mirror_commands.add_parser(
        "recommend",
        help="show the best responsive HTTPS mirror",
    )
    mirror_recommend.add_argument(
        "--path",
        type=Path,
        help="alternate mirror-list path",
    )
    mirror_apply = mirror_commands.add_parser(
        "apply",
        help="select one mirror after creating an atomic backup",
    )
    mirror_apply.add_argument("url", help="exact HTTPS URL already present in the list")
    mirror_apply.add_argument("--path", type=Path, help="alternate mirror-list path")

    updates = commands.add_parser(
        "updates",
        help="check or show BlackArch catalog changes",
    )
    updates_commands = updates.add_subparsers(dest="updates_command", required=True)
    updates_check = updates_commands.add_parser(
        "check",
        help="compare the bundled catalog with the live official catalog",
    )
    updates_check.add_argument(
        "--url",
        default=CATALOG_URL,
        help="HTTPS catalog URL to compare",
    )
    updates_commands.add_parser("show", help="show the last saved change report")

    self_update = commands.add_parser(
        "self-update",
        help="check for or securely apply a BlackForge release",
    )
    self_update_mode = self_update.add_mutually_exclusive_group()
    self_update_mode.add_argument(
        "--check",
        action="store_true",
        help="check only (also the default)",
    )
    self_update_mode.add_argument(
        "--apply",
        action="store_true",
        help="verify and install an available release",
    )

    environment = commands.add_parser(
        "env",
        help="export or safely reproduce an Arch security-tool environment",
    )
    environment_commands = environment.add_subparsers(
        dest="environment_command",
        required=True,
    )
    environment_export = environment_commands.add_parser(
        "export",
        help="record explicitly installed security packages",
    )
    environment_export.add_argument("path", type=Path, help="destination JSON manifest")
    environment_import = environment_commands.add_parser(
        "import",
        help="validate and plan an exported environment",
    )
    environment_import.add_argument("path", type=Path, help="environment JSON manifest")
    environment_import.add_argument(
        "--apply",
        action="store_true",
        help="apply the reviewed plan; import is plan-only by default",
    )
    environment_import.add_argument(
        "--allow-newer",
        action="store_true",
        help="accept current signed rolling-repository versions",
    )

    maintenance = commands.add_parser(
        "maintenance",
        help="browse Recently maintained and Needs attention tool groups",
    )
    maintenance_commands = maintenance.add_subparsers(
        dest="maintenance_command",
        required=True,
    )
    maintenance_summary = maintenance_commands.add_parser(
        "summary",
        help="show maintenance-evidence counts",
    )
    maintenance_summary.add_argument(
        "--stale-years",
        choices=(3, 5),
        type=int,
        default=3,
        help="activity cutoff in years (default: 3)",
    )
    maintenance_list = maintenance_commands.add_parser(
        "list",
        help="list tools by maintenance group or evidence status",
    )
    maintenance_list.add_argument(
        "--group",
        choices=("current", "attention"),
        default=None,
        help="top-level group (default: attention)",
    )
    maintenance_list.add_argument(
        "--status",
        choices=("current", "stale", "unknown", "archived"),
        help="filter by historical activity status (not observation freshness)",
    )
    maintenance_list.add_argument(
        "--stale-years",
        choices=(3, 5),
        type=int,
        default=3,
        help="activity cutoff in years (default: 3)",
    )
    maintenance_list.add_argument(
        "--limit",
        type=_positive_int,
        default=100,
        help="maximum rows to show (default: 100)",
    )

    collection = commands.add_parser(
        "collection",
        help="browse and apply reviewed security-tool collections",
    )
    collection_commands = collection.add_subparsers(
        dest="collection_command",
        required=True,
    )
    collection_commands.add_parser("list", help="list built-in collections")
    collection_show = collection_commands.add_parser("show", help="show one collection")
    collection_show.add_argument("name", help="built-in collection ID")
    collection_apply = collection_commands.add_parser(
        "apply",
        help="plan or install one built-in collection",
    )
    collection_apply.add_argument("name", help="built-in collection ID")
    collection_apply.add_argument(
        "--apply",
        action="store_true",
        help="install after review; plan-only by default",
    )
    collection_apply.add_argument(
        "--snapshot",
        action="store_true",
        help="create a Snapper snapshot immediately before installation",
    )

    audit = commands.add_parser(
        "audit",
        help="audit outdated, vulnerable, unavailable, and keyring states",
    )
    audit.add_argument(
        "--output",
        type=Path,
        help="save the complete JSON report",
    )

    lock = commands.add_parser(
        "lock",
        help="create version locks, compare drift, or export an SBOM",
    )
    lock_commands = lock.add_subparsers(dest="lock_command", required=True)
    lock_create = lock_commands.add_parser(
        "create", help="record exact installed versions"
    )
    lock_create.add_argument("path", type=Path, help="destination lockfile")
    lock_create.add_argument(
        "names",
        nargs="*",
        help="security packages (default: all recognized installed tools)",
    )
    lock_compare = lock_commands.add_parser(
        "compare", help="compare this machine with a lockfile"
    )
    lock_compare.add_argument("path", type=Path, help="lockfile to compare")
    lock_sbom = lock_commands.add_parser(
        "sbom", help="export CycloneDX or SPDX JSON from a lockfile"
    )
    lock_sbom.add_argument("path", type=Path, help="source lockfile")
    lock_sbom.add_argument("output", type=Path, help="destination SBOM JSON")
    lock_sbom.add_argument(
        "--format", choices=("cyclonedx", "spdx"), default="cyclonedx"
    )

    snapshot = commands.add_parser(
        "snapshot",
        help="detect Snapper, create snapshots, or plan cache-based rollback",
    )
    snapshot_commands = snapshot.add_subparsers(dest="snapshot_command", required=True)
    snapshot_commands.add_parser("status", help="check Btrfs and Snapper readiness")
    snapshot_create = snapshot_commands.add_parser(
        "create", help="plan or create one Snapper snapshot"
    )
    snapshot_create.add_argument("--description", default="BlackForge manual snapshot")
    snapshot_create.add_argument(
        "--apply", action="store_true", help="create the snapshot; plan-only by default"
    )
    snapshot_rollback = snapshot_commands.add_parser(
        "rollback-plan", help="find exact versions in pacman's cache"
    )
    snapshot_rollback.add_argument(
        "lockfile", type=Path, help="BlackForge lockfile with desired versions"
    )
    snapshot_rollback.add_argument(
        "--cache", type=Path, default=Path("/var/cache/pacman/pkg")
    )

    community = commands.add_parser(
        "community",
        help="browse, validate, and apply reviewed data-only community presets",
    )
    community_commands = community.add_subparsers(
        dest="community_command", required=True
    )
    community_commands.add_parser(
        "list", help="list release-reviewed community presets"
    )
    community_show = community_commands.add_parser(
        "show", help="show one reviewed preset"
    )
    community_show.add_argument("name")
    community_validate = community_commands.add_parser(
        "validate", help="validate a local preset without installing it"
    )
    community_validate.add_argument("path", type=Path)
    community_compare = community_commands.add_parser(
        "compare", help="compare two bundled IDs or local preset files"
    )
    community_compare.add_argument("left")
    community_compare.add_argument("right")
    community_apply = community_commands.add_parser(
        "apply", help="plan or install a reviewed preset"
    )
    community_apply.add_argument("name")
    community_apply.add_argument(
        "--apply",
        action="store_true",
        help="install after review; plan-only by default",
    )
    community_apply.add_argument(
        "--snapshot",
        action="store_true",
        help="create a Snapper snapshot before installation",
    )

    aur = commands.add_parser(
        "aur",
        help="opt in to read-only AUR metadata discovery",
    )
    aur.add_argument(
        "--enable-aur",
        action="store_true",
        help="acknowledge that AUR content is unsupported and user-submitted",
    )
    aur_commands = aur.add_subparsers(dest="aur_command", required=True)
    aur_search = aur_commands.add_parser(
        "search", help="search metadata; never download or execute PKGBUILDs"
    )
    aur_search.add_argument("query", nargs="+")
    aur_search.add_argument("--limit", type=_positive_int, default=25)
    aur_info_parser = aur_commands.add_parser(
        "info", help="show metadata for one exact AUR package"
    )
    aur_info_parser.add_argument("name")

    dashboard = commands.add_parser(
        "dashboard",
        help="build a portable HTML maintenance dashboard",
    )
    dashboard_commands = dashboard.add_subparsers(
        dest="dashboard_command", required=True
    )
    dashboard_build = dashboard_commands.add_parser(
        "build", help="write a script-free HTML report"
    )
    dashboard_build.add_argument("path", type=Path)
    dashboard_build.add_argument(
        "--record", action="store_true", help="append this observation to local history"
    )
    dashboard_build.add_argument(
        "--history", type=Path, help="alternate JSON history path"
    )

    integration = commands.add_parser(
        "integration",
        help="generate systemd files or PackageKit-compatible status JSON",
    )
    integration_commands = integration.add_subparsers(
        dest="integration_command", required=True
    )
    systemd = integration_commands.add_parser(
        "systemd", help="generate an optional disabled user timer"
    )
    systemd.add_argument("path", type=Path, help="destination directory")
    integration_commands.add_parser(
        "packagekit", help="emit PackageKit-style package IDs and status values"
    )

    workspace = commands.add_parser(
        "workspace",
        help="create, plan, apply, and verify reproducible tool workspaces",
    )
    workspace_commands = workspace.add_subparsers(
        dest="workspace_command", required=True
    )
    workspace_create = workspace_commands.add_parser(
        "create", help="create a data-only workspace manifest"
    )
    workspace_create.add_argument("path", type=Path)
    workspace_create.add_argument("packages", nargs="*")
    workspace_create.add_argument("--preset", help="reviewed community preset ID")
    workspace_create.add_argument(
        "--snapshot-policy",
        choices=("off", "when-available"),
        default="off",
    )
    workspace_create.add_argument("--force", action="store_true")
    for name, help_text in (
        ("show", "validate and show a workspace manifest"),
        ("plan", "show the non-mutating installation plan"),
        ("verify", "compare the saved lock with installed packages"),
    ):
        action = workspace_commands.add_parser(name, help=help_text)
        action.add_argument("path", type=Path)
    workspace_apply = workspace_commands.add_parser(
        "apply", help="install a workspace and write its lock and SBOM"
    )
    workspace_apply.add_argument("path", type=Path)
    workspace_apply.add_argument(
        "--apply", action="store_true", help="install after review; plan-only by default"
    )
    workspace_migrate = workspace_commands.add_parser(
        "migrate",
        help="preview and explicitly migrate a schema-v1 workspace",
    )
    workspace_migrate.add_argument("path", type=Path)
    return parser


def _confirm(prompt: str) -> bool:
    if not sys.stdin.isatty():
        raise BackendError("Confirmation requires a terminal; use --yes or --dry-run")
    answer = input(f"{prompt} [y/N] ").strip().casefold()
    return answer in {"y", "yes"}


def _normalize_global_options(argv: Sequence[str]) -> list[str]:
    values = list(argv)
    global_flags = {
        "--json",
        "--dry-run",
        "-y",
        "--yes",
        "--no-color",
        "--version",
    }
    hoisted: list[str] = []
    remaining: list[str] = []
    index = 0
    while index < len(values):
        value = values[index]
        if value == "--":
            remaining.extend(values[index:])
            break
        if value in global_flags:
            hoisted.append(value)
        elif value == "--catalog":
            if index + 1 >= len(values):
                remaining.append(value)
            else:
                hoisted.extend((value, values[index + 1]))
                index += 1
        elif value.startswith("--catalog="):
            hoisted.append(value)
        else:
            remaining.append(value)
        index += 1
    return [*hoisted, *remaining]


def _subparser_action(parser: argparse.ArgumentParser):
    return next(
        (
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        ),
        None,
    )


def _resolve_help_parser(
    parser: argparse.ArgumentParser,
    path: Sequence[str],
) -> argparse.ArgumentParser:
    current = parser
    for component in path:
        action = _subparser_action(current)
        if action is None or component not in action.choices:
            raise CatalogError(f"Unknown help topic: {' '.join(path)}")
        current = action.choices[component]
    return current


def _all_help_parsers(
    parser: argparse.ArgumentParser,
) -> list[tuple[str, argparse.ArgumentParser]]:
    result: list[tuple[str, argparse.ArgumentParser]] = []
    seen: set[int] = set()

    def visit(current: argparse.ArgumentParser, prefix: str) -> None:
        action = _subparser_action(current)
        if action is None:
            return
        for name, child in action.choices.items():
            identity = id(child)
            if identity in seen:
                continue
            seen.add(identity)
            path = f"{prefix} {name}".strip()
            result.append((path, child))
            visit(child, path)

    visit(parser, "")
    return result


def _print_command_help(
    parser: argparse.ArgumentParser,
    path: Sequence[str],
    *,
    show_all: bool = False,
) -> int:
    if show_all:
        parser.print_help()
        for topic, command_parser in _all_help_parsers(parser):
            print(f"\n{'=' * 78}\nblackforge {topic}\n{'=' * 78}")
            command_parser.print_help()
        return 0
    _resolve_help_parser(parser, path).print_help()
    return 0


def _print_turkish_help(path: Sequence[str]) -> int:
    topic = " ".join(path) if path else "baslangic"
    guides = {
        "baslangic": (
            "BlackForge hizli Turkce yardim\n"
            "  blackforge search nmap       Arac ara\n"
            "  blackforge --dry-run install amass  Kurulumu onizle\n"
            "  blackforge community list   Topluluk paketlerini listele\n"
            "  blackforge audit            Guvenlik ve guncellik denetimi\n"
            "  blackforge help --all       Butun Ingilizce komut ayrintilari\n"
        ),
        "install": (
            "Kurulum: blackforge install [--snapshot] [--setup-repo] PAKET...\n"
            "Once guvenli onizleme: blackforge --dry-run install PAKET\n"
            "Onay istemeden devam etmek icin: -y (yalnizca plani inceledikten sonra).\n"
        ),
        "community": (
            "Topluluk koleksiyonlari yalnizca incelenmis paket adlari icerir.\n"
            "  blackforge community list\n"
            "  blackforge community show KIMLIK\n"
            "  blackforge community apply KIMLIK          Önizleme\n"
            "  blackforge community apply KIMLIK --apply  Kurulum\n"
        ),
        "audit": (
            "Denetim: blackforge audit [--output rapor.json]\n"
            "Eski, guvenlik acigi bulunan, depoda olmayan paketleri ve anahtarligi ayirir.\n"
        ),
    }
    if topic not in guides:
        raise CatalogError(
            f"Turkce hizli yardim konusu yok: {topic}. Ayrinti icin `blackforge help {topic}` kullanin."
        )
    print(guides[topic])
    return 0


def _display_tools(tools: Sequence, as_json: bool) -> None:
    payloads = [_tool_payload(tool) for tool in tools]
    if as_json:
        emit_json(payloads)
        return
    table(
        ["Name", "Version", "Source", "Category", "Description"],
        (
            (
                item["name"],
                item["version"],
                item["source"],
                item["category"],
                item["description"],
            )
            for item in payloads
        ),
    )


def _tool_payload(tool) -> dict[str, object]:
    if isinstance(tool, ArchTool):
        value = tool.to_dict()
        return {
            **value,
            "source": f"Arch/{tool.repository}",
            "category": ", ".join(tool.categories),
        }
    return {
        **tool.to_dict(),
        "source": "BlackArch",
    }


def _build_tui_metadata(
    tools: Sequence[object], backend: PacmanBackend
) -> dict[str, TuiMetadata]:
    installed: dict[str, str] | None = None
    available: dict[str, str] | None = None
    if backend.supported:
        try:
            installed = backend.installed_packages()
            available = backend.available_packages()
        except BackendError:
            installed = None
            available = None
    maintenance = load_bundled_maintenance(required=True)
    result: dict[str, TuiMetadata] = {}
    for tool in tools:
        if isinstance(tool, ArchTool):
            reference = tool.id
            source = "arch"
            group = "unknown"
            status = "unknown"
            freshness = "unknown"
            checked_at = None
            repository_available = (
                None if available is None else tool.name in available
            )
        else:
            reference = tool.name
            source = "blackarch"
            evidence = maintenance.for_tool(tool.name)
            group = evidence.top_group
            status = evidence.status.value
            freshness = observation_freshness(evidence.checked_at)
            checked_at = evidence.checked_at.isoformat() if evidence.checked_at else None
            repository_available = (
                None
                if available is None or not backend.repo_enabled
                else tool.name in available
            )
        result[reference] = TuiMetadata(
            source=source,
            installed=None if installed is None else tool.name in installed,
            available=repository_available,
            maintenance_group=group,
            maintenance_status=status,
            maintenance_freshness=freshness,
            maintenance_checked_at=checked_at,
        )
    return result


def _build_install_center_controller(
    catalog: Catalog,
    backend: PacmanBackend,
) -> InstallCenterController:
    arch_catalog = bundled_arch_catalog()

    def readiness() -> ReadinessReport:
        return probe_readiness(backend)

    def apply_setup(action: SetupAction, confirmer) -> SetupOutcome:
        if action.key != "enable-blackarch":
            raise TuiError(f"Unsupported setup action: {action.key}")
        if backend.repo_enabled:
            return SetupOutcome(action.key, "unchanged", "BlackArch is already enabled")
        backend.require_supported()
        script, digest, _sha1, checksum_matched = backend.download_strap()
        try:
            if not checksum_matched:
                raise BackendError("The official BlackArch strap checksum did not match")
            prompt = (
                "Enable the official BlackArch repository using verified strap.sh "
                f"SHA-256 {digest}?"
            )
            if action.requires_confirmation and not confirmer(prompt):
                return SetupOutcome(action.key, "cancelled", "Setup cancelled")
            result = backend.enable_repo(script)
            if result.returncode != 0:
                detail = result.stderr.strip() or result.stdout.strip()
                return SetupOutcome(
                    action.key,
                    "failed",
                    detail or f"Setup exited with status {result.returncode}",
                )
            return SetupOutcome(
                action.key,
                "completed",
                "The official BlackArch repository is now enabled",
            )
        finally:
            try:
                script.unlink()
            except OSError:
                pass

    def search(
        query: str,
        filters: dict[str, str],
    ) -> tuple[InstallCandidate, ...]:
        installed: dict[str, str] | None = None
        available: dict[str, str] | None = None
        if backend.supported:
            try:
                installed = backend.installed_packages()
                available = backend.available_packages()
            except BackendError:
                installed = None
                available = None
        maintenance = load_bundled_maintenance(required=True)
        terms = query.casefold().split()
        candidates: list[InstallCandidate] = []
        for tool in catalog.tools:
            reference = SourceQualifiedReference(
                InstallSource.BLACKARCH,
                "blackarch",
                tool.name,
            )
            evidence = maintenance.for_tool(tool.name)
            available_state = (
                None
                if available is None or not backend.repo_enabled
                else tool.name in available
            )
            candidates.append(
                InstallCandidate(
                    identity=reference.identity,
                    install_ref=reference,
                    name=tool.name,
                    source="blackarch",
                    repository="blackarch",
                    description=tool.description,
                    categories=(tool.category,),
                    commands=(),
                    version=tool.version or None,
                    download_size_bytes=None,
                    installed_size_bytes=None,
                    installed=None if installed is None else tool.name in installed,
                    available=available_state,
                    maintenance_group=evidence.top_group,
                    maintenance_status=evidence.status.value,
                    maintenance_freshness=observation_freshness(
                        evidence.checked_at
                    ),
                    maintenance_checked_at=(
                        evidence.checked_at.isoformat()
                        if evidence.checked_at
                        else None
                    ),
                    file_evidence="Package file list is collected during planning",
                    runtime_evidence="Security tools are never executed by BlackForge",
                    health_summary=(
                        "Catalog and upstream-maintenance metadata only; runtime "
                        "compatibility is not claimed"
                    ),
                    installable=True,
                )
            )
        for tool in arch_catalog.tools:
            reference = SourceQualifiedReference(
                InstallSource.OFFICIAL_ARCH,
                tool.repository,
                tool.name,
            )
            candidates.append(
                InstallCandidate(
                    identity=reference.identity,
                    install_ref=reference,
                    name=tool.name,
                    source="official-arch",
                    repository=tool.repository,
                    description=tool.description,
                    categories=tool.categories,
                    commands=tool.commands,
                    version=tool.version,
                    download_size_bytes=None,
                    installed_size_bytes=None,
                    installed=None if installed is None else tool.name in installed,
                    available=None if available is None else tool.name in available,
                    maintenance_group="unknown",
                    maintenance_status="unknown",
                    maintenance_freshness="unknown",
                    maintenance_checked_at=None,
                    file_evidence=(
                        "Reviewed official Arch package metadata; the exact file list "
                        "is collected during planning"
                    ),
                    runtime_evidence="Security tools are never executed by BlackForge",
                    health_summary=(
                        "Signed reviewed package metadata; runtime compatibility is "
                        "not claimed"
                    ),
                    installable=True,
                )
            )

        def matches(candidate: InstallCandidate) -> bool:
            searchable = " ".join(
                (
                    candidate.identity,
                    candidate.name,
                    candidate.description,
                    *candidate.categories,
                )
            ).casefold()
            if terms and not all(term in searchable for term in terms):
                return False
            if filters.get("source") not in {None, candidate.source}:
                return False
            if filters.get("category") not in {None, *candidate.categories}:
                return False
            for field in ("installed", "available"):
                expected = filters.get(field)
                if expected is not None:
                    actual = _boolean_filter(getattr(candidate, field))
                    if actual != expected:
                        return False
            return filters.get("maintenance") in {
                None,
                candidate.maintenance_status,
            }

        return tuple(
            sorted(
                (candidate for candidate in candidates if matches(candidate)),
                key=lambda item: item.identity,
            )
        )

    def save_workspace(
        path: Path,
        items: Sequence[SourceQualifiedReference],
        force: bool,
    ):
        return create_workspace(
            path,
            [item.identity for item in items],
            force=force,
            blackarch=catalog,
            arch=arch_catalog,
        )

    def export_plan(path: Path, plan) -> Path:
        destination = path.absolute()
        atomic_write_json_durable(destination, plan.to_dict())
        return destination

    resolver = InstallReferenceResolver(blackarch=catalog, arch=arch_catalog)

    return InstallCenterController(
        InstallCenterServices(
            backend=backend,
            journal=TransactionJournal(),
            readiness=readiness,
            apply_setup=apply_setup,
            search=search,
            save_workspace=save_workspace,
            export_plan=export_plan,
            resolve_reference=lambda identity: resolver.resolve_many((identity,))[0],
        )
    )


def _boolean_filter(value: bool | None) -> str:
    return "unknown" if value is None else "yes" if value else "no"


def _resolve_package_target(catalog: Catalog, reference: str) -> str:
    if reference.startswith(("blackarch:", "arch:")):
        try:
            return InstallReferenceResolver(
                blackarch=catalog,
                arch=bundled_arch_catalog(),
            ).resolve_many((reference,))[0].package_target
        except SourceError as exc:
            raise CatalogError(str(exc)) from exc
    if reference in catalog.by_name:
        return reference
    try:
        return resolve_arch_tool(reference).package_target
    except SourceError as exc:
        raise CatalogError(
            f"Unknown BlackArch or curated official Arch package: {reference}"
        ) from exc


def _resolve_package_targets(catalog: Catalog, references: Sequence[str]) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for reference in references:
        target = _resolve_package_target(catalog, reference)
        if target not in seen:
            targets.append(target)
            seen.add(target)
    if not targets:
        raise CatalogError("At least one package is required")
    return targets


def _resolve_removal_names(catalog: Catalog, references: Sequence[str]) -> list[str]:
    names: list[str] = []
    for value in references:
        if (
            value.startswith(("arch:", "blackarch:"))
            or "/" in value
            or value in catalog.by_name
            or is_curated_arch_tool(value)
        ):
            name = _target_name(_resolve_package_target(catalog, value))
        else:
            name = validate_package_names([value])[0]
        if name not in names:
            names.append(name)
    return names


def _select_package_targets(args: argparse.Namespace, catalog: Catalog) -> list[str]:
    selectors = sum(
        (
            bool(args.names),
            bool(getattr(args, "category", None)),
            bool(getattr(args, "profile", None)),
        )
    )
    if selectors > 1:
        raise CatalogError(
            "Choose package names, --category, or --profile; do not combine them"
        )
    if args.names:
        return _resolve_package_targets(catalog, args.names)
    if getattr(args, "category", None):
        if args.category in catalog.categories:
            return [tool.name for tool in catalog.categories[args.category]]
        arch_tools = list_arch_tools(category=args.category)
        if arch_tools:
            return [tool.package_target for tool in arch_tools]
        raise CatalogError(f"Unknown category: {args.category}")
    if getattr(args, "profile", None):
        _, names = read_profile(args.profile)
        return _resolve_package_targets(catalog, names)
    raise CatalogError("Provide package names, --category, or --profile")


def _display_plan(plan, as_json: bool) -> None:
    if as_json:
        emit_json(plan.to_dict())
        return
    print(f"Operation: {plan.operation}")
    print(f"Packages: {len(plan.requested)} requested")
    print(f"Command: {command_preview(plan.command)}")
    if plan.dependencies:
        print("Resolved dependencies: " + ", ".join(plan.dependencies))
    if plan.conflicts:
        print("Conflicts: " + ", ".join(plan.conflicts))
    if plan.download_size_bytes is not None:
        print(f"Download: {_human_bytes(plan.download_size_bytes)}")
    if plan.installed_size_bytes is not None:
        print(f"Installed size: {_human_bytes(plan.installed_size_bytes)}")
    if plan.free_disk_bytes is not None:
        print(f"Free disk: {_human_bytes(plan.free_disk_bytes)}")
    for warning in plan.warnings:
        print(f"Warning: {warning}")


def _human_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def _target_name(target: str) -> str:
    return target.split("/", 1)[-1]


def _target_ref(target: str) -> str:
    return f"arch:{_target_name(target)}" if "/" in target else f"blackarch:{target}"


def _v2_reference(target: str) -> str:
    if target.startswith(("arch:", "blackarch:")):
        return target
    if target.startswith("blackarch/"):
        return f"blackarch:{target.removeprefix('blackarch/')}"
    if "/" in target:
        return f"arch:{target}"
    arch_tool = bundled_arch_catalog().by_name.get(target)
    blackarch_tool = bundled_catalog().by_name.get(target)
    if arch_tool and blackarch_tool:
        raise BackendError(
            f"Bare package name {target!r} is ambiguous; qualify its source"
        )
    if arch_tool:
        return arch_tool.id
    return f"blackarch:{target}"


def _requires_blackarch(targets: Sequence[str]) -> bool:
    return any(
        "/" not in target or target.startswith("blackarch/") for target in targets
    )


def _supports_plan_v2(backend: object) -> bool:
    return all(
        callable(getattr(backend, name, None))
        for name in (
            "resolve_references",
            "operation_targets",
            "plan_evidence",
            "state_fingerprint",
            "require_signature_policy",
            "transaction_argv",
            "apply_transaction",
        )
    )


def _operation_versions(
    installed: dict[str, str],
    targets: Sequence[str],
) -> dict[str, str | None]:
    return {
        _target_ref(target): installed.get(_target_name(target)) for target in targets
    }


def _recorded_package_operation(
    backend: PacmanBackend,
    action: str,
    targets: Sequence[str],
    execute,
    *,
    retries: int = 0,
    purge: bool = False,
    snapshot_policy: str = "off",
) -> int:
    if isinstance(backend, PacmanBackend):
        if retries > 2:
            raise BackendError("--retries cannot exceed 2 in the safe transaction path")
        operation = {
            "environment-import": "install",
            "install": "install",
            "remove": "remove",
            "undo": "remove",
            "upgrade": "upgrade",
        }.get(action)
        if operation is None:
            raise BackendError(f"Unsupported package transaction action: {action}")
        options = OperationOptions(
            assume_yes=True,
            stage_downloads=retries > 0,
            snapshot_policy=snapshot_policy,
            purge=purge,
            max_download_attempts=retries + 1,
        )
        references = [_v2_reference(target) for target in targets]
        plan = prepare_operation(operation, references, backend, options)
        outcome = execute_operation(
            plan,
            backend,
            TransactionJournal(),
            options,
            confirmer=lambda _prompt: True,
        )
        if outcome.status == "completed" and outcome.record is not None:
            try:
                HistoryStore().append(
                    make_history_record(
                        outcome.record.transaction_id,
                        action,
                        _operation_versions(dict(outcome.record.installed_before), targets),
                        _operation_versions(dict(outcome.record.installed_after), targets),
                    )
                )
            except HistoryError as exc:
                print(
                    "Warning: package operation succeeded but history was not saved: "
                    f"{exc}"
                )
            return 0
        if outcome.status in {"drifted", "diverged", "needs-review"}:
            return 3
        if outcome.record and outcome.record.result.returncode is not None:
            return outcome.record.result.returncode
        return 1
    if retries > 9:
        raise BackendError("--retries cannot exceed 9")
    before = backend.installed_packages()
    references = [_target_ref(target) for target in targets]
    journal = TransactionJournal()
    transaction = journal.begin(
        action,
        references,
        max_attempts=retries + 1,
    )
    current = transaction
    while True:
        try:
            result = execute()
        except BaseException as exc:
            failed = journal.mark_failed(current.transaction_id, exc)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            if not failed.retryable:
                raise
            current = journal.resume(current.transaction_id)
            print(
                f"Retrying after a recognized {failed.retry_category} failure "
                f"(attempt {current.attempt}/{current.max_attempts})..."
            )
            continue
        if result.returncode == 0:
            journal.mark_completed(current.transaction_id)
            break
        detail = (result.stderr or result.stdout).strip() or (
            f"pacman exited with status {result.returncode}"
        )
        failed = journal.mark_failed(current.transaction_id, detail)
        if not failed.retryable:
            return result.returncode
        current = journal.resume(current.transaction_id)
        print(
            f"Retrying after a recognized {failed.retry_category} failure "
            f"(attempt {current.attempt}/{current.max_attempts})..."
        )
    try:
        after = backend.installed_packages()
    except BackendError as exc:
        print(
            "Warning: the package operation succeeded, but its final installed "
            f"versions could not be recorded: {exc}"
        )
        return 0
    try:
        HistoryStore().append(
            make_history_record(
                transaction.transaction_id,
                action,
                _operation_versions(before, targets),
                _operation_versions(after, targets),
            )
        )
    except HistoryError as exc:
        print(f"Warning: package operation succeeded but history was not saved: {exc}")
    return 0


def _operation_result_exit_code(outcome) -> int:
    if outcome.status in {"completed", "preview", "cancelled"}:
        return 0
    if outcome.status in {"drifted", "diverged", "needs-review"}:
        return 1
    if outcome.record and outcome.record.result.returncode is not None:
        return 0 if outcome.record.result.returncode == 0 else 1
    return 1


def _display_plan_v2(plan, *, as_json: bool) -> None:
    if as_json:
        emit_json(plan.to_dict())
        return
    table(
        ["Plan", "Value"],
        (
            ("operation", plan.operation),
            ("requested", len(plan.requested)),
            ("resolved", len(plan.packages)),
            ("snapshot", plan.snapshot.policy),
            ("staged downloads", plan.stage_downloads),
            ("command", command_preview(plan.apply_argv)),
            ("digest", plan.digest),
        ),
    )
    for warning in plan.warnings:
        print(f"Warning: {warning}")


def _execute_primary_plan(
    operation: str,
    references: Sequence[str],
    backend: PacmanBackend,
    options: OperationOptions,
    *,
    as_json: bool,
) -> int:
    plan = prepare_operation(operation, references, backend, options)
    if not as_json or options.dry_run:
        _display_plan_v2(plan, as_json=as_json)
    if options.dry_run:
        return 0
    outcome = execute_operation(
        plan,
        backend,
        TransactionJournal(),
        options,
        confirmer=_confirm,
    )
    if as_json:
        payload: dict[str, object] = {
            "status": outcome.status,
            "plan_schema": plan.schema_version,
            "plan_digest": plan.digest,
        }
        if outcome.record is not None:
            payload.update(
                {
                    "transaction_id": outcome.record.transaction_id,
                    "transaction_phase": outcome.record.phase,
                    "actual_changes": [
                        change.to_dict() for change in outcome.record.actual_changes
                    ],
                }
            )
        if outcome.drift is not None:
            payload["drift"] = {
                "confirmed_digest": plan.digest,
                "current_digest": (
                    outcome.current_plan.digest if outcome.current_plan else None
                ),
                "changed_fields": list(outcome.drift.changed_fields),
            }
        emit_json(payload)
    elif outcome.status != "completed":
        print(f"Operation result: {outcome.status}")
    return _operation_result_exit_code(outcome)


def _catalog_refresh_has_changes(payload: dict[str, object]) -> bool:
    reconciliation = payload["reconciliation"]
    assert isinstance(reconciliation, dict)
    counts = reconciliation["counts"]
    assert isinstance(counts, dict)
    return any(int(counts[name]) for name in ("added", "removed", "changed"))


def _display_catalog_refresh(payload: dict[str, object], as_json: bool) -> None:
    if as_json:
        emit_json(payload)
        return
    table(
        ["Field", "Value"],
        (
            (name, payload[name])
            for name in ("operation", "path", "tools", "source", "saved")
            if name in payload
        ),
    )
    reconciliation = payload["reconciliation"]
    assert isinstance(reconciliation, dict)
    counts = reconciliation["counts"]
    assert isinstance(counts, dict)
    print(
        "Changes: "
        f"added={counts['added']}, removed={counts['removed']}, changed={counts['changed']}"
    )
    for section in ("added", "removed"):
        values = reconciliation[section]
        assert isinstance(values, list)
        for tool in values:
            assert isinstance(tool, dict)
            print(f"{section[:-1].capitalize()}: {tool['name']}")
    changed = reconciliation["changed"]
    assert isinstance(changed, list)
    for change in changed:
        assert isinstance(change, dict)
        fields = change["fields"]
        assert isinstance(fields, dict)
        for field, value in fields.items():
            assert isinstance(value, dict)
            print(
                f"Changed: {change['name']} {field}: "
                f"{value['before']} -> {value['after']}"
            )


def _run_catalog_refresh(
    args: argparse.Namespace,
    fallback_catalog: Catalog,
    *,
    operation: str | None = None,
) -> int:
    destination = args.output or default_cache_path()
    previous = Catalog.read(destination) if destination.exists() else fallback_catalog
    candidate = download_catalog(args.url)
    read_only = args.dry_run or args.diff or args.check
    payload = refresh_catalog(
        previous,
        candidate,
        destination,
        dry_run=read_only,
        approval_reason=args.approve_removals,
    )
    if operation is not None:
        payload = {"operation": operation, **payload}
    _display_catalog_refresh(payload, args.json)
    return 1 if args.check and _catalog_refresh_has_changes(payload) else 0


def _run_primary_update(
    args: argparse.Namespace,
    catalog: Catalog,
    backend: PacmanBackend,
) -> int:
    if args.update_command == "catalog":
        return _run_catalog_refresh(args, catalog, operation="catalog-update")
    if args.update_command == "app":
        release = check_latest()
        if not args.apply or args.dry_run:
            emit_json(release.to_dict()) if args.json else table(
                ["Field", "Value"], release.to_dict().items()
            )
            return 0
        if not args.yes and not _confirm(
            f"Update BlackForge {__version__} to {release.version}?"
        ):
            return 0
        print(apply_release(release))
        return 0
    backend.require_supported()
    if args.update_command == "repositories":
        return _execute_primary_plan(
            "refresh",
            (),
            backend,
            OperationOptions(dry_run=args.dry_run, assume_yes=args.yes),
            as_json=args.json,
        )
    targets = _resolve_package_targets(catalog, args.names) if args.names else []
    references = [_v2_reference(target) for target in targets]
    return _execute_primary_plan(
        "upgrade",
        references,
        backend,
        OperationOptions(
            dry_run=args.dry_run,
            assume_yes=args.yes,
            snapshot_policy=args.snapshot_policy,
        ),
        as_json=args.json,
    )


def _run_install(
    args: argparse.Namespace, catalog: Catalog, backend: PacmanBackend
) -> int:
    names = _select_package_targets(args, catalog)
    needs_blackarch = _requires_blackarch(names)
    can_prepare_v2 = (
        _supports_plan_v2(backend)
        and backend.supported
        and (not needs_blackarch or backend.repo_enabled)
    )
    if can_prepare_v2:
        return _execute_primary_plan(
            "install",
            [_v2_reference(name) for name in names],
            backend,
            OperationOptions(
                dry_run=args.dry_run,
                assume_yes=args.yes,
                stage_downloads=(
                    bool(getattr(args, "stage_downloads", False))
                    or getattr(args, "retries", 0) > 0
                ),
                snapshot_policy=(
                    getattr(args, "snapshot_policy", None)
                    or ("required" if getattr(args, "snapshot", False) else "off")
                ),
                max_download_attempts=min(3, getattr(args, "retries", 0) + 1),
            ),
            as_json=args.json,
        )
    planning_backend = (
        backend
        if backend.supported and (not needs_blackarch or backend.repo_enabled)
        else None
    )
    plan = plan_install(names, backend=planning_backend, assume_yes=args.yes)
    if args.dry_run:
        setup_required = (
            getattr(args, "setup_repo", False)
            and _requires_blackarch(names)
            and not backend.repo_enabled
        )
        if args.json:
            emit_json(
                {
                    **plan.to_dict(),
                    "blackarch_repository_setup_required": setup_required,
                }
            )
            return 0
        if setup_required:
            print("Would enable the official BlackArch repository first.")
        _display_plan(plan, False)
        return 0
    backend.require_supported()
    if needs_blackarch and not backend.repo_enabled:
        if getattr(args, "setup_repo", False):
            setup_args = argparse.Namespace(
                strap_sha256=None,
                dry_run=False,
                yes=args.yes,
            )
            setup_result = _repo_enable(setup_args, backend)
            if setup_result != 0:
                return setup_result
            args.setup_repo = False
            return _run_install(args, catalog, backend)
        else:
            raise BackendError(
                "The [blackarch] repository is not enabled. Run `blackforge setup` "
                "once, or add `--setup-repo` to this install command."
            )
    plan = plan_install(names, backend=backend, assume_yes=args.yes)
    _display_plan(plan, False)
    if not args.yes and not _confirm(f"Install {len(names)} package(s) with pacman?"):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "install",
        names,
        lambda: backend.install(names),
        retries=getattr(args, "retries", 0),
        snapshot_policy=(
            getattr(args, "snapshot_policy", None)
            or ("required" if getattr(args, "snapshot", False) else "off")
        ),
    )


def _workspace_payload(root: Path) -> dict[str, object]:
    manifest = read_workspace(root)
    payload = manifest.to_dict()
    payload.setdefault("packages", list(manifest.packages))
    payload.setdefault("preset", manifest.preset)
    payload.update(
        {
            "path": str(root.resolve()),
            "manifest": str(root.resolve() / "blackforge.workspace.json"),
        }
    )
    return payload


def _handle_workspace(args: argparse.Namespace, backend: PacmanBackend) -> int:
    root = args.path.resolve()
    if args.workspace_command == "create":
        if args.dry_run:
            manifest_path = root / WORKSPACE_FILENAME
            if manifest_path.exists() and not args.force:
                raise WorkspaceError(f"Workspace already exists: {manifest_path}")
            manifest = build_workspace_manifest(
                root,
                args.packages,
                preset_id=args.preset,
                snapshot_policy=args.snapshot_policy,
            )
            payload = {
                **manifest.to_dict(),
                "packages": list(manifest.packages),
                "preset": manifest.preset,
                "operation": "workspace-create",
                "path": str(root),
                "saved": False,
            }
            emit_json(payload) if args.json else table(["Field", "Value"], payload.items())
            return 0
        create_workspace(
            root,
            args.packages,
            preset_id=args.preset,
            snapshot_policy=args.snapshot_policy,
            force=args.force,
        )
        payload = _workspace_payload(root)
        emit_json(payload) if args.json else print(f"Created workspace: {root}")
        return 0

    if args.workspace_command == "migrate":
        migration = plan_workspace_migration(root)
        payload = {
            "operation": "workspace-migrate",
            "path": str(root),
            "source_sha256": migration.source_sha256,
            "changed_fields": list(migration.changed_fields),
            "before": migration.before.to_dict(),
            "after": migration.after.to_dict(),
            "applied": False,
        }
        if args.dry_run:
            emit_json(payload) if args.json else table(
                ["Field", "Value"],
                (
                    ("Workspace", root),
                    ("Source SHA-256", migration.source_sha256),
                    ("Changed fields", ", ".join(migration.changed_fields)),
                    ("New schema", migration.after.schema_version),
                    ("Snapshot policy", migration.after.snapshot_policy),
                    ("Applied", False),
                ),
            )
            return 0
        if not args.yes and not _confirm(
            f"Migrate workspace {root} from schema 1 to schema 2?"
        ):
            print("Cancelled.")
            return 0
        migrated = apply_workspace_migration(root, migration)
        payload["after"] = migrated.to_dict()
        payload["applied"] = True
        emit_json(payload) if args.json else print(f"Migrated workspace: {root}")
        return 0

    manifest = read_workspace(root)
    if args.workspace_command == "show":
        payload = _workspace_payload(root)
        if args.json:
            emit_json(payload)
        else:
            table(
                ["Field", "Value"],
                (
                    ("name", manifest.name),
                    ("packages", len(manifest.packages)),
                    ("snapshot policy", manifest.snapshot_policy),
                    ("lockfile", manifest.lockfile),
                    ("SBOM", manifest.sbom),
                ),
            )
        return 0

    if args.workspace_command == "verify":
        backend.require_supported()
        lock_path = workspace_artifact_path(root, manifest.lockfile)
        result = compare_lock(read_lock(lock_path), backend.installed_packages())
        if args.json:
            emit_json(result)
        else:
            table(
                ["State", "Count"],
                (
                    ("matched", len(result["matched"])),
                    ("missing", len(result["missing"])),
                    ("version drift", len(result["version_drift"])),
                ),
            )
        return 0 if result["matches"] else 3

    targets = list(workspace_targets(manifest))
    needs_blackarch = _requires_blackarch(targets)
    planning_backend = (
        backend
        if backend.supported and (not needs_blackarch or backend.repo_enabled)
        else None
    )
    plan = plan_install(targets, backend=planning_backend, assume_yes=args.yes)
    if args.workspace_command == "plan" or args.dry_run:
        _display_plan(plan, args.json)
        return 0

    backend.require_supported()
    if needs_blackarch and not backend.repo_enabled:
        raise BackendError(
            "The [blackarch] repository is not enabled. Run `blackforge setup` first."
        )
    if _supports_plan_v2(backend) and shutil.which("pacman") is not None:
        lock_cache: dict[str, object] = {}
        names = [target.rsplit("/", 1)[-1] for target in targets]

        def build_lock_artifact(_operation):
            value = create_lock(backend, names)
            lock_cache.clear()
            lock_cache.update(value)
            return value

        def build_sbom_artifact(_operation, format_name: str):
            value = lock_cache or build_lock_artifact(_operation)
            return sbom_from_lock(value, format_name)

        outcome = apply_workspace(
            root,
            services=WorkspaceApplyServices(
                backend=backend,
                journal=TransactionJournal(),
                state_lock=PackageStateLock(
                    OperationOptions().state_lock_path
                ),
                build_lock=build_lock_artifact,
                build_cyclonedx=lambda operation: build_sbom_artifact(
                    operation, "cyclonedx"
                ),
                build_spdx=lambda operation, workspace: (
                    build_sbom_artifact(operation, "spdx")
                    if workspace.artifacts.spdx_sbom is not None
                    else None
                ),
            ),
            options=OperationOptions(
                assume_yes=args.yes,
                snapshot_policy={
                    "when-available": "optional",
                    "optional": "optional",
                    "required": "required",
                }.get(manifest.snapshot_policy, "off"),
            ),
            confirmer=_confirm,
        )
        if outcome.status != "completed":
            return _operation_result_exit_code(outcome)
        loaded = read_workspace(root)
        payload = {
            "operation": "workspace-apply",
            "packages": len(targets),
            "plan_schema": outcome.plan.schema_version,
            "plan_digest": outcome.plan.digest,
            "transaction_phase": outcome.record.phase if outcome.record else None,
            "lockfile": str(workspace_artifact_path(root, loaded.lockfile)),
            "sbom": str(workspace_artifact_path(root, loaded.sbom)),
        }
        emit_json(payload) if args.json else table(["Artifact", "Path"], payload.items())
        return 0
    if not args.json:
        _display_plan(plan, False)
    if not args.yes and not _confirm(
        f"Install {len(targets)} workspace package(s) with pacman?"
    ):
        print("Cancelled.")
        return 1
    result = _recorded_package_operation(
        backend,
        "install",
        targets,
        lambda: backend.install(targets),
        snapshot_policy={
            "when-available": "optional",
            "optional": "optional",
            "required": "required",
        }.get(manifest.snapshot_policy, "off"),
    )
    if result != 0:
        return result
    names = [target.rsplit("/", 1)[-1] for target in targets]
    lock_value = create_lock(backend, names)
    sbom_value = sbom_from_lock(lock_value, "cyclonedx")
    lock_path = write_workspace_lock(root, manifest, lock_value)
    sbom_path = write_workspace_sbom(
        root,
        manifest,
        sbom_value,
    )
    payload = {
        "operation": "workspace-apply",
        "packages": len(targets),
        "plan": plan.to_dict(),
        "lockfile": str(lock_path),
        "sbom": str(sbom_path),
    }
    emit_json(payload) if args.json else table(["Artifact", "Path"], payload.items())
    return 0


def _doctor(
    backend: PacmanBackend,
    catalog: Catalog,
    as_json: bool,
    *,
    fix: bool = False,
    dry_run: bool = False,
    install_completions: bool = False,
) -> int:
    checks: dict[str, object] = {
        "operating_system": platform.system(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "pacman_found": shutil.which("pacman") is not None,
        "sudo_found": shutil.which("sudo") is not None,
        "blackarch_repo_enabled": backend.repo_enabled,
        "catalog_tools": len(catalog.tools),
        "catalog_fetched_at": catalog.fetched_at,
        "catalog_source": catalog.source,
    }
    actions = doctor_repair_plan(install_completions=install_completions)
    repairs = (
        apply_doctor_repairs(actions, dry_run=dry_run)
        if fix
        else actions
    )
    checks["repairs"] = [action.to_dict() for action in repairs]
    if as_json:
        emit_json(checks)
    else:
        table(
            ["Check", "Value"],
            ((key, value) for key, value in checks.items() if key != "repairs"),
        )
        if repairs:
            print("\nSafe user-local repairs:")
            table(
                ["Status", "Action", "Path", "Reason"],
                (
                    (action.status, action.kind, action.path, action.reason)
                    for action in repairs
                ),
            )
    if fix and any(action.status == "failed" for action in repairs):
        return 1
    return 0 if backend.supported and backend.repo_enabled else 2


def _show_tool_info(
    reference: str,
    catalog: Catalog,
    backend: PacmanBackend,
    as_json: bool,
) -> int:
    installed_version: str | None = None
    if backend.supported:
        installed_version = backend.installed_packages().get(
            reference.split("/", 1)[-1].split(":", 1)[-1]
        )
    blackarch_name = reference.removeprefix("blackarch:")
    retired = next(
        (
            event
            for event in reversed(catalog.retirement_history)
            if event["name"].casefold() == blackarch_name.casefold()
            and event["returned_at"] is None
        ),
        None,
    )
    if retired is not None:
        retired_tool = retired["tool"]
        assert isinstance(retired_tool, dict)
        tool = Tool.from_dict(retired_tool)
        payload: dict[str, object] = {
            **tool.to_dict(),
            "source": "BlackArch",
            "repository": "blackarch",
            "package_target": tool.name,
            "installed_version": installed_version,
            "install_state": "installed" if installed_version else "not-installed",
            "catalog_status": "retired",
            "installable": False,
            "last_seen_at": retired["last_seen_at"],
            "retired_at": retired["retired_at"],
            "maintenance": {
                "status": "retired",
                "freshness": "unknown",
                "last_activity_at": None,
                "checked_at": None,
                "last_attempt_at": None,
                "observation_error": "",
                "evidence_url": tool.website,
                "note": (
                    "Retired catalog metadata is historical and does not establish "
                    "current availability or runtime compatibility."
                ),
            },
            "maintenance_note": (
                "Upstream activity evidence is not a runtime compatibility test."
            ),
        }
    elif blackarch_name in catalog.by_name:
        tool = catalog.by_name[blackarch_name]
        evidence = load_bundled_maintenance().for_tool(tool.name)
        payload: dict[str, object] = {
            **tool.to_dict(),
            "source": "BlackArch",
            "repository": "blackarch",
            "package_target": tool.name,
            "installed_version": installed_version,
            "install_state": "installed" if installed_version else "not-installed",
            "maintenance": evidence.to_dict(),
            "maintenance_note": (
                "Upstream activity evidence is not a runtime compatibility test."
            ),
        }
    else:
        tool = resolve_arch_tool(reference)
        payload = {
            **tool.to_dict(),
            "source": tool.source_label,
            "installed_version": installed_version,
            "install_state": "installed" if installed_version else "not-installed",
            "maintenance": {
                "status": "unknown",
                "top_group": "needs-attention",
                "freshness": "unknown",
                "last_activity_at": None,
                "checked_at": None,
                "last_attempt_at": None,
                "observation_error": "",
                "evidence_url": tool.official_url,
                "evidence_kind": "official-arch-package-metadata",
                "confidence": "high",
                "note": (
                    "Official Arch package availability does not establish upstream "
                    "maintenance activity or runtime compatibility."
                ),
            },
        }
    if as_json:
        emit_json(payload)
        return 0
    maintenance = payload["maintenance"]
    assert isinstance(maintenance, dict)
    rows = [
        ("Name", payload["name"]),
        ("Source", payload["source"]),
        ("Repository", payload["repository"]),
        ("Catalog status", payload.get("catalog_status", "active")),
        ("Installable", "yes" if payload.get("installable", True) else "no"),
        ("Version", payload["version"]),
        ("Installed", payload["installed_version"] or "no"),
        (
            "Category",
            payload.get("category") or ", ".join(payload.get("categories", [])),
        ),
        (
            "Maintenance",
            (
                f"{maintenance.get('status', 'unknown')} / "
                f"{maintenance.get('freshness', 'unknown')}"
            ),
        ),
        ("Evidence checked", maintenance.get("checked_at") or "unknown"),
        ("Last activity", maintenance.get("last_activity_at") or "unknown"),
        ("Last seen", payload.get("last_seen_at") or "-"),
        ("Retired", payload.get("retired_at") or "-"),
        ("Evidence", maintenance.get("evidence_url") or "-"),
        ("Website", payload.get("website") or "-"),
        ("Description", payload["description"]),
    ]
    table(["Field", "Value"], rows)
    return 0


def _repo_enable(args: argparse.Namespace, backend: PacmanBackend) -> int:
    if backend.repo_enabled:
        print("The [blackarch] repository is already configured.")
        return 0
    backend.require_supported()
    script, digest, sha1, checksum_matched = backend.download_strap(
        reviewed_sha256=args.strap_sha256
    )
    try:
        print(f"Downloaded official script: {script}")
        print(f"SHA-256: {digest}")
        checksum_state = (
            "matched" if checksum_matched else "MISMATCH - exact SHA-256 approved"
        )
        print(f"Official SHA-1 check: {sha1} ({checksum_state})")
        if not checksum_matched:
            print(
                "WARNING: The downloaded root setup script does not match the "
                "pinned BlackArch checksum."
            )
        preview = "\n".join(
            script.read_text(encoding="utf-8", errors="replace").splitlines()[:12]
        )
        print("\nFirst 12 lines:\n")
        print(preview)
        if args.dry_run:
            print("\nDry run: the script was not executed.")
            return 0
        if not args.yes and not _confirm(
            "Run this official BlackArch setup script as root?"
        ):
            print("Cancelled.")
            return 1
        return backend.enable_repo(script).returncode
    finally:
        try:
            script.unlink()
        except OSError:
            pass


def _interactive(
    catalog: Catalog, backend: PacmanBackend, args: argparse.Namespace
) -> int:
    while True:
        print(
            "\nBlackForge\n"
            f"Catalog: {len(catalog.tools)} tools / {len(catalog.categories)} categories\n"
            "1) Search tools\n"
            "2) Browse categories\n"
            "3) System doctor\n"
            "4) Repository status\n"
            "5) Quit"
        )
        choice = input("> ").strip()
        if choice == "1":
            query = input("Search: ").strip()
            _display_tools(catalog.search(query, limit=25), False)
        elif choice == "2":
            table(
                ["Category", "Tools"],
                ((name, len(tools)) for name, tools in catalog.categories.items()),
            )
            category = input("Category (blank to go back): ").strip()
            if category:
                _display_tools(catalog.categories.get(category, [])[:100], False)
        elif choice == "3":
            _doctor(backend, catalog, False)
        elif choice == "4":
            print("enabled" if backend.repo_enabled else "not enabled")
        elif choice in {"5", "q", "quit"}:
            return 0


def _handle_plan(args: argparse.Namespace, backend: PacmanBackend) -> int:
    planning_backend = backend if backend.supported else None
    if args.plan_command == "install":
        value = plan_install(args.names, backend=planning_backend, assume_yes=args.yes)
    elif args.plan_command == "remove":
        value = plan_remove(
            args.names,
            backend=planning_backend,
            assume_yes=args.yes,
            purge=args.purge,
        )
    else:
        value = plan_upgrade(args.names, backend=planning_backend, assume_yes=args.yes)
    _display_plan(value, args.json)
    return 0


def _history_payload(record) -> dict[str, object]:
    return record.to_dict()


def _handle_history(args: argparse.Namespace, backend: PacmanBackend) -> int:
    store = HistoryStore()
    if args.history_command == "list":
        records = list(reversed(store.records()))[: args.limit]
        if args.json:
            emit_json([_history_payload(record) for record in records])
        else:
            table(
                ["Transaction", "When", "Action", "Outcome", "Packages"],
                (
                    (
                        record.transaction_id,
                        record.created_at,
                        record.action,
                        record.outcome,
                        len(record.packages),
                    )
                    for record in records
                ),
            )
        return 0
    record = store.get(args.transaction_id)
    if args.history_command == "show":
        if args.json:
            emit_json(_history_payload(record))
        else:
            table(
                ["Package", "Change", "Before", "After"],
                (
                    (
                        change.ref.qualified,
                        change.action,
                        change.before_version or "-",
                        change.after_version or "-",
                    )
                    for change in record.packages
                ),
            )
        return 0
    undo = plan_undo(record)
    if not args.apply or args.dry_run:
        if args.json:
            emit_json(undo.to_dict())
        else:
            table(
                ["Package", "Undo action", "Exact", "Reason"],
                (
                    (
                        step.ref.qualified,
                        step.action,
                        step.exact,
                        step.reason,
                    )
                    for step in undo.steps
                ),
            )
            print("\nPlan only: exact downgrades are never guessed.")
        return 0
    if not undo.automatic_execution_supported:
        raise HistoryError(
            "This transaction cannot be fully undone automatically. Review the "
            "plan; BlackForge will not apply a partial or guessed rollback."
        )
    removable = [
        step
        for step in undo.steps
        if step.action == "remove-newly-installed" and step.exact
    ]
    if not removable:
        raise HistoryError(
            "This transaction has no newly installed packages that can be safely removed"
        )
    backend.require_supported()
    installed = backend.installed_packages()
    changes = {change.ref.qualified: change for change in record.packages}
    targets: list[str] = []
    names: list[str] = []
    for step in removable:
        target = _ref_target(step.ref)
        name = _target_name(target)
        current_version = installed.get(name)
        if current_version is None:
            continue
        expected_version = changes[step.ref.qualified].after_version
        if current_version != expected_version:
            raise HistoryError(
                f"{step.ref.qualified} changed after transaction "
                f"{record.transaction_id}: recorded {expected_version}, "
                f"currently {current_version}. Refusing automatic removal."
            )
        targets.append(target)
        names.append(name)
    if not names:
        print("The newly installed packages are already absent; nothing to undo.")
        return 0
    value = plan_remove(names, backend=backend, assume_yes=args.yes)
    _display_plan(value, False)
    if not args.yes and not _confirm(
        f"Remove {len(names)} package(s) newly installed by this transaction?"
    ):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "undo",
        targets,
        lambda: backend.remove(names),
    )


def _ref_target(ref: PackageRef, catalog: Catalog | None = None) -> str:
    if ref.source == "arch":
        return resolve_arch_tool(ref.name).package_target
    blackarch = catalog or bundled_catalog()
    if ref.name not in blackarch.by_name:
        raise CatalogError(
            f"{ref.qualified} is not present in the trusted BlackArch catalog"
        )
    return ref.name


def _handle_resume(args: argparse.Namespace, backend: PacmanBackend) -> int:
    journal = TransactionJournal()
    requested_id = getattr(args, "transaction_id", None)
    failed = (
        journal.get(requested_id)
        if requested_id
        else next(
            (
                record
                for record in reversed(journal.records())
                if record.status == "failed"
            ),
            None,
        )
    )
    if failed is None:
        raise TransactionError("No failed transaction is available to resume")
    if failed.status != "failed":
        raise TransactionError(
            f"Transaction {failed.transaction_id} is {failed.status}, not failed"
        )
    metadata = journal.resume_metadata(failed.transaction_id)
    if not args.apply or args.dry_run:
        if args.json:
            emit_json(metadata.to_dict())
        else:
            table(
                ["Field", "Value"],
                (
                    ("Transaction", metadata.transaction_id),
                    ("Can resume", metadata.can_resume),
                    ("Attempt", f"{metadata.attempt}/{metadata.max_attempts}"),
                    ("Remaining", len(metadata.remaining_packages)),
                    ("Reason", metadata.reason),
                ),
            )
        return 0 if metadata.can_resume else 3
    backend.require_supported()
    targets = [_ref_target(ref) for ref in metadata.remaining_packages]
    operation = {
        "environment-import": "install",
        "install": "install",
        "remove": "remove",
        "undo": "remove",
        "upgrade": "upgrade",
    }.get(failed.action)
    if operation is None:
        raise TransactionError(
            f"Automatic resume is unsupported for {failed.action!r}"
        )
    references = [_v2_reference(target) for target in targets]
    options = OperationOptions(
        assume_yes=True,
        max_download_attempts=1,
    )
    plan = prepare_operation(operation, references, backend, options)
    _display_plan_v2(plan, as_json=False)
    if not getattr(args, "yes", False) and not _confirm(render_confirmation(plan)):
        print("Cancelled.")
        return 1
    pending = journal.resume(failed.transaction_id)
    try:
        outcome = execute_operation(
            plan,
            backend,
            journal,
            options,
            confirmer=lambda _prompt: True,
        )
    except BaseException as exc:
        journal.mark_failed(pending.transaction_id, exc)
        raise
    if outcome.status == "completed" and outcome.record is not None:
        journal.mark_completed(pending.transaction_id)
        try:
            HistoryStore().append(
                make_history_record(
                    pending.transaction_id,
                    pending.action,
                    _operation_versions(
                        dict(outcome.record.installed_before), targets
                    ),
                    _operation_versions(
                        dict(outcome.record.installed_after), targets
                    ),
                )
            )
        except HistoryError as exc:
            print(
                "Warning: resumed package operation succeeded but history was "
                f"not saved: {exc}"
            )
        print(f"Transaction {pending.transaction_id} completed.")
        return 0
    result = outcome.record.result if outcome.record is not None else None
    detail = (
        result.error
        if result is not None and result.error
        else f"Safe resume ended in {outcome.status!r}; no blind retry was attempted"
    )
    journal.mark_failed(pending.transaction_id, detail)
    if result is not None and result.returncode is not None:
        return result.returncode
    return 3 if outcome.status in {"drifted", "diverged", "needs-review"} else 1


def _handle_mirror(args: argparse.Namespace) -> int:
    path = args.path or DEFAULT_MIRRORLIST
    if args.mirror_command == "list":
        mirrors = list_mirrors(path)
        if args.json:
            emit_json([mirror.to_dict() for mirror in mirrors])
        else:
            table(
                ["Enabled", "Scheme", "Supported", "URL", "Reason"],
                (
                    (
                        mirror.enabled,
                        mirror.scheme,
                        mirror.supported,
                        mirror.url,
                        mirror.reason,
                    )
                    for mirror in mirrors
                ),
            )
        return 0
    if args.mirror_command in {"test", "recommend"}:
        mirrors = list_mirrors(path)
        timeout = float(getattr(args, "timeout", 5))
        results = test_mirrors(mirrors, timeout=timeout)
        if args.mirror_command == "recommend":
            best = recommend_mirror(results)
            if best is None:
                raise MirrorError("No responsive HTTPS BlackArch mirror was found")
            if args.json:
                emit_json(best.to_dict())
            else:
                print(f"Recommended: {best.mirror.url} ({best.latency_ms:.1f} ms)")
            return 0
        if args.json:
            emit_json([result.to_dict() for result in results])
        else:
            table(
                ["Status", "Latency ms", "Enabled", "URL", "Error"],
                (
                    (
                        result.status,
                        result.latency_ms or "-",
                        result.mirror.enabled,
                        result.mirror.url,
                        result.error,
                    )
                    for result in results
                ),
            )
        return 0 if any(result.successful for result in results) else 3
    if args.dry_run:
        mirrors = list_mirrors(path)
        selected = next(
            (mirror for mirror in mirrors if mirror.url == args.url),
            None,
        )
        if selected is None:
            raise MirrorError("Selected mirror is not present in the mirror list")
        if selected.scheme != "https":
            raise MirrorError("Only HTTPS mirrors may be applied")
        would_change = not selected.enabled or any(
            mirror.enabled and mirror.url != selected.url for mirror in mirrors
        )
        payload = {
            "operation": "mirror-apply",
            "path": str(path),
            "selected_url": args.url,
            "would_change": would_change,
            "dry_run": True,
            "note": (
                "The mirror list was not changed. A backup is created only when "
                "the reviewed selection changes the file."
            ),
        }
        emit_json(payload) if args.json else table(
            ["Field", "Value"],
            payload.items(),
        )
        return 0
    approved = args.yes or _confirm(
        f"Select {args.url} in {path} and create a timestamped backup?"
    )
    if not approved:
        print("Cancelled.")
        return 1
    result = apply_mirror(
        path,
        args.url,
        approved=approved is True,
        expected_path=path,
    )
    if args.json:
        emit_json(result.to_dict())
    elif result.changed:
        print(f"Selected {result.selected_url}\nBackup: {result.backup}")
    else:
        print(f"{result.selected_url} is already selected; no file was changed.")
    return 0


def _display_update_report(report, as_json: bool) -> None:
    if as_json:
        emit_json(report.to_dict())
        return
    table(
        ["Check", "Count"],
        (
            ("Previous catalog", report.old_count),
            ("Live catalog", report.new_count),
            ("Added", len(report.added)),
            ("Removed", len(report.removed)),
            ("Version changes", len(report.changed)),
        ),
    )
    if report.added:
        print("Added: " + ", ".join(report.added[:20]))
    if report.removed:
        print("Removed: " + ", ".join(report.removed[:20]))


def _handle_updates(args: argparse.Namespace) -> int:
    if args.updates_command == "check":
        live = download_catalog(args.url)
        report = compare_catalogs(bundled_catalog().tools, live.tools)
        if not args.dry_run:
            save_report(report)
    else:
        report = read_report()
    _display_update_report(report, args.json)
    return 0


def _environment_current(
    catalog: Catalog,
    backend: PacmanBackend,
) -> dict[str, str]:
    installed = backend.installed_packages()
    values = {
        f"blackarch:{name}": version
        for name, version in installed.items()
        if name in catalog.by_name
    }
    values.update(
        {
            f"arch:{name}": installed[name]
            for name in bundled_arch_catalog().by_name
            if name in installed
        }
    )
    return values


def _handle_environment(
    args: argparse.Namespace,
    catalog: Catalog,
    backend: PacmanBackend,
) -> int:
    if args.environment_command == "export":
        backend.require_supported()
        current = _environment_current(catalog, backend)
        manifest = create_environment(
            args.path.stem or "blackforge-environment",
            current,
        )
        if not args.dry_run:
            manifest = export_environment(
                args.path,
                manifest.name,
                manifest.packages,
                created_at=manifest.created_at,
            )
        emit_json(manifest.to_dict()) if args.json else print(
            f"Would export {len(manifest.packages)} packages to {args.path}"
            if args.dry_run
            else f"Exported {len(manifest.packages)} packages to {args.path}"
        )
        return 0
    manifest = read_environment(args.path)
    for package in manifest.packages:
        _ref_target(package.ref, catalog)
    current = _environment_current(catalog, backend) if backend.supported else {}
    import_plan = plan_environment_import(manifest, current)
    if args.json and (not args.apply or args.dry_run):
        emit_json(import_plan.to_dict())
    elif not args.apply or args.dry_run:
        table(
            ["State", "Count"],
            (
                ("Install", len(import_plan.install)),
                ("Already satisfied", len(import_plan.satisfied)),
                ("Version drift", len(import_plan.version_drift)),
                ("Ignored extras", len(import_plan.ignored_extras)),
            ),
        )
        print(import_plan.note)
    if not args.apply or args.dry_run:
        return 0
    backend.require_supported()
    if (import_plan.install or import_plan.version_drift) and not args.allow_newer:
        raise EnvironmentFileError(
            "The environment requires package installation or has version drift. "
            "Exact rolling-release versions cannot be promised; review the plan "
            "and rerun with --allow-newer to install current signed versions."
        )
    packages = [item.ref for item in import_plan.install]
    if args.allow_newer:
        packages.extend(item.ref for item in import_plan.version_drift)
    targets = [_ref_target(ref, catalog) for ref in packages]
    if not targets:
        print("Environment is already satisfied.")
        return 0
    value = plan_install(targets, backend=backend, assume_yes=args.yes)
    _display_plan(value, False)
    if not args.yes and not _confirm(
        f"Install {len(targets)} package(s) from this environment?"
    ):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "environment-import",
        targets,
        lambda: backend.install(targets),
    )


def _handle_maintenance(args: argparse.Namespace, catalog: Catalog) -> int:
    snapshot = load_bundled_maintenance(stale_years=args.stale_years, required=True)
    records = [(name, snapshot.for_tool(name)) for name in catalog.by_name]
    if args.maintenance_command == "summary":
        counts = {"current": 0, "stale": 0, "unknown": 0, "archived": 0}
        freshness_counts = {"fresh": 0, "expired": 0, "unknown": 0}
        for _, evidence in records:
            counts[evidence.status.value] += 1
            freshness_counts[observation_freshness(evidence.checked_at)] += 1
        payload = {
            "catalog_tools": len(records),
            "recently_maintained": counts["current"],
            "needs_attention": len(records) - counts["current"],
            **counts,
            "cutoff_years": args.stale_years,
            "generated_at": (
                snapshot.generated_at.isoformat() if snapshot.generated_at else None
            ),
            "observation_freshness": freshness_counts,
        }
        if args.json:
            emit_json(payload)
        else:
            rows = [
                (key, value)
                for key, value in payload.items()
                if key != "observation_freshness"
            ]
            rows.extend(
                (f"observation_{key}", value)
                for key, value in freshness_counts.items()
            )
            table(["Maintenance view", "Tools"], rows)
        return 0
    if args.status == "current" and args.group not in {None, "current"}:
        raise MaintenanceError("Status 'current' belongs to --group current")
    if args.status in {"stale", "unknown", "archived"} and args.group not in {
        None,
        "attention",
    }:
        raise MaintenanceError(f"Status {args.status!r} belongs to --group attention")
    group = args.group
    if group is None:
        group = "current" if args.status == "current" else "attention"
    required_group = "current" if group == "current" else "needs-attention"
    selected = [
        (name, evidence)
        for name, evidence in records
        if evidence.top_group == required_group
        and (args.status is None or evidence.status.value == args.status)
    ][: args.limit]
    payload = [
        {
            "name": name,
            "category": catalog.by_name[name].category,
            **evidence.to_dict(),
        }
        for name, evidence in selected
    ]
    if args.json:
        emit_json(payload)
    else:
        table(
            [
                "Name",
                "Historical status",
                "Freshness",
                "Checked",
                "Last activity",
                "Category",
                "Evidence",
            ],
            (
                (
                    item["name"],
                    item["status"],
                    item["freshness"],
                    item["checked_at"] or "unknown",
                    item["last_activity_at"] or "unknown",
                    item["category"],
                    item["evidence_url"] or "-",
                )
                for item in payload
            ),
        )
    return 0


def _handle_collection(
    args: argparse.Namespace,
    backend: PacmanBackend,
) -> int:
    if args.collection_command == "list":
        presets = list_presets()
        if args.json:
            emit_json([preset.to_dict() for preset in presets])
        else:
            table(
                ["ID", "Name", "Packages", "Description"],
                (
                    (
                        preset.id,
                        preset.name,
                        len(preset.packages),
                        preset.description,
                    )
                    for preset in presets
                ),
            )
        return 0
    preset = resolve_preset(args.name)
    packages = resolve_preset_packages(preset)
    if args.collection_command == "show":
        payload = {
            **preset.to_dict(),
            "resolved_packages": [package.to_dict() for package in packages],
        }
        if args.json:
            emit_json(payload)
        else:
            table(
                ["Source", "Repository", "Package", "Pacman target"],
                (
                    (
                        package.source,
                        package.repository,
                        package.name,
                        package.package_target,
                    )
                    for package in packages
                ),
            )
        return 0
    targets = [package.package_target for package in packages]
    planning_backend = backend if backend.supported else None
    value = plan_install(targets, backend=planning_backend, assume_yes=args.yes)
    _display_plan(value, args.json and (not args.apply or args.dry_run))
    if not args.apply or args.dry_run:
        return 0
    backend.require_supported()
    if _requires_blackarch(targets) and not backend.repo_enabled:
        raise BackendError("Enable BlackArch first with `blackforge setup`")
    if not args.yes and not _confirm(f"Install collection {preset.name}?"):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "install",
        targets,
        lambda: backend.install(targets),
        snapshot_policy="required" if getattr(args, "snapshot", False) else "off",
    )


def _handle_community(args: argparse.Namespace, backend: PacmanBackend) -> int:
    if args.community_command == "list":
        presets = bundled_community_presets()
        if args.json:
            emit_json([preset.to_dict() for preset in presets])
        else:
            table(
                ["ID", "Name", "Packages", "Authors", "Tags"],
                (
                    (
                        preset.id,
                        preset.name,
                        len(preset.packages),
                        ", ".join(preset.authors),
                        ", ".join(preset.tags),
                    )
                    for preset in presets
                ),
            )
        return 0
    if args.community_command == "validate":
        preset = read_community_preset(args.path)
        payload = {
            **preset.to_dict(),
            "resolved_packages": [
                item.to_dict() for item in preset.resolved_packages()
            ],
        }
        if args.json:
            emit_json(payload)
        else:
            print(
                f"Valid data-only preset: {preset.id} ({len(preset.packages)} packages)"
            )
        return 0
    if args.community_command == "compare":
        comparison = compare_community_presets(
            resolve_community_operand(args.left),
            resolve_community_operand(args.right),
        )
        if args.json:
            emit_json(comparison)
        else:
            left = comparison["left"]
            right = comparison["right"]
            print(
                f"{left['id']} {left['version']} vs "
                f"{right['id']} {right['version']}"
            )
            table(
                ["Group", "Package"],
                (
                    (group.replace("_", " "), package)
                    for group in ("only_left", "shared", "only_right")
                    for package in comparison[group]
                ),
            )
        return 0
    preset = resolve_community_preset(args.name)
    packages = preset.resolved_packages()
    payload = {
        **preset.to_dict(),
        "resolved_packages": [item.to_dict() for item in packages],
    }
    if args.community_command == "show":
        if args.json:
            emit_json(payload)
        else:
            print(f"{preset.name}\n{preset.description}\n")
            table(
                ["Source", "Repository", "Package"],
                ((item.source, item.repository, item.name) for item in packages),
            )
        return 0
    targets = [item.package_target for item in packages]
    plan = plan_install(
        targets, backend=backend if backend.supported else None, assume_yes=args.yes
    )
    _display_plan(plan, args.json and (not args.apply or args.dry_run))
    if not args.apply or args.dry_run:
        return 0
    backend.require_supported()
    if _requires_blackarch(targets) and not backend.repo_enabled:
        raise BackendError("Enable BlackArch first with `blackforge setup`")
    if not args.yes and not _confirm(
        f"Install reviewed community preset {preset.name}?"
    ):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "install",
        targets,
        lambda: backend.install(targets),
        snapshot_policy="required" if getattr(args, "snapshot", False) else "off",
    )


def _handle_lock(args: argparse.Namespace, backend: PacmanBackend) -> int:
    if args.lock_command == "create":
        value = create_lock(backend, args.names)
        if not args.dry_run:
            write_lock(args.path, value)
        if args.json:
            emit_json({**value, "output": str(args.path), "saved": not args.dry_run})
        else:
            action = "Would write" if args.dry_run else "Wrote"
            print(f"{action} {len(value['packages'])} locked packages to {args.path}")
        return 0
    value = read_lock(args.path)
    if args.lock_command == "compare":
        backend.require_supported()
        result = compare_lock(value, backend.installed_packages())
        if args.json:
            emit_json(result)
        else:
            table(
                ["State", "Package", "Locked", "Installed"],
                (
                    (
                        state,
                        item["name"],
                        item["version"],
                        item.get("installed_version") or "-",
                    )
                    for state, key in (
                        ("missing", "missing"),
                        ("drift", "version_drift"),
                        ("matched", "matched"),
                    )
                    for item in result[key]
                ),
            )
        return 0 if result["matches"] else 2
    sbom = sbom_from_lock(value, args.format)
    if not args.dry_run:
        atomic_write_json(args.output, sbom)
    if args.json:
        emit_json(
            {
                "output": str(args.output),
                "format": args.format,
                "saved": not args.dry_run,
            }
        )
    else:
        print(
            ("Would write" if args.dry_run else "Wrote")
            + f" {args.format} SBOM to {args.output}"
        )
    return 0


def _handle_snapshot(args: argparse.Namespace) -> int:
    if args.snapshot_command == "status":
        value = snapshot_status().to_dict()
        emit_json(value) if args.json else table(["Check", "Value"], value.items())
        return 0 if value["ready"] else 2
    if args.snapshot_command == "create":
        result = create_snapshot(
            args.description, apply=args.apply and not args.dry_run
        )
        payload = {
            "command": result.args,
            "planned": result.planned,
            "snapshot_id": result.stdout.strip() or None,
        }
        emit_json(payload) if args.json else table(["Field", "Value"], payload.items())
        return 0
    lock = read_lock(args.lockfile)
    versions = {
        str(item["name"]): str(item["version"])
        for item in lock["packages"]
        if isinstance(item, dict)
    }
    value = pacman_cache_rollback_plan(versions, cache=args.cache)
    emit_json(value) if args.json else table(
        ["Field", "Value"],
        (
            ("complete", value["complete"]),
            ("archives", len(value["archives"])),
            ("missing", len(value["missing"])),
            (
                "command",
                command_preview(value["command"])
                if value["command"]
                else "unavailable",
            ),
        ),
    )
    return 0 if value["complete"] else 2


def _handle_aur(args: argparse.Namespace) -> int:
    if not args.enable_aur:
        raise AurError(
            "AUR discovery is opt-in. Re-run with `--enable-aur`; BlackForge will read metadata only."
        )
    if args.aur_command == "search":
        value = search_aur(" ".join(args.query), limit=args.limit)
        if args.json:
            emit_json(value)
        else:
            table(
                [
                    "Name",
                    "Version",
                    "Maintainer",
                    "Votes",
                    "Out of date",
                    "Description",
                ],
                (
                    (
                        item["name"],
                        item["version"],
                        item["maintainer"] or "orphan",
                        item["votes"],
                        item["out_of_date"] or "no",
                        item["description"],
                    )
                    for item in value
                ),
            )
        return 0 if value else 1
    value = aur_info(args.name)
    emit_json(value) if args.json else table(["Field", "Value"], value.items())
    return 0


def run(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    json_requested = "--json" in raw_argv
    try:
        args = parser.parse_args(_normalize_global_options(raw_argv))
    except CliUsageError as exc:
        if json_requested:
            emit_json(
                {
                    "error": {
                        "kind": "usage",
                        "message": exc.message,
                        "exit_code": 2,
                    }
                }
            )
            print(f"blackforge: {exc.message}", file=sys.stderr)
        else:
            print(exc.usage, file=sys.stderr, end="")
            print(f"blackforge: error: {exc.message}", file=sys.stderr)
            raise SystemExit(2) from exc
        return 2
    if not args.command:
        if sys.stdin.isatty():
            args.command = "interactive"
        else:
            parser.print_help()
            return 0

    if args.command == "help":
        if args.lang == "tr":
            return _print_turkish_help(args.path)
        return _print_command_help(parser, args.path, show_all=args.all)
    if args.command == "version":
        print(f"blackforge {__version__}")
        return 0

    backend = PacmanBackend(dry_run=args.dry_run, assume_yes=args.yes)

    if args.command in {"sync", "update-catalog"}:
        return _run_catalog_refresh(args, load_catalog(args.catalog))

    if args.command == "plan":
        return _handle_plan(args, backend)
    if args.command == "history":
        return _handle_history(args, backend)
    if args.command == "resume":
        return _handle_resume(args, backend)
    if args.command == "mirror":
        return _handle_mirror(args)
    if args.command == "updates":
        return _handle_updates(args)
    if args.command == "self-update":
        release = check_latest()
        if not args.apply or args.dry_run:
            payload = release.to_dict()
            if args.json:
                emit_json(payload)
            else:
                table(["Field", "Value"], payload.items())
            return 0
        if not args.yes and not _confirm(
            f"Update BlackForge {__version__} to {release.version}?"
        ):
            print("Cancelled.")
            return 1
        print(apply_release(release))
        return 0
    if args.command == "collection":
        return _handle_collection(args, backend)
    if args.command == "community":
        return _handle_community(args, backend)
    if args.command == "audit":
        value = audit_host(backend)
        payload = value.to_dict()
        if args.output and not args.dry_run:
            atomic_write_json(args.output, payload)
        if args.json:
            emit_json(payload)
        else:
            states = payload["states"]
            table(
                ["State", "Count"],
                (
                    ("outdated", len(states["outdated"])),
                    ("vulnerable", len(states["vulnerable"])),
                    ("unavailable", len(states["unavailable"])),
                    ("keyring healthy", payload["keyring"]["healthy"]),
                ),
            )
            if not payload["arch_audit"]["available"]:
                print("\nAdvisory helper: " + str(payload["arch_audit"]["note"]))
        return value.exit_code
    if args.command == "lock":
        return _handle_lock(args, backend)
    if args.command == "snapshot":
        return _handle_snapshot(args)
    if args.command == "workspace":
        return _handle_workspace(args, backend)
    if args.command == "aur":
        return _handle_aur(args)
    if args.command == "setup":
        if args.setup_command in {"check", "repair", "completions"}:
            setup_catalog = load_catalog(args.catalog)
            return _doctor(
                backend,
                setup_catalog,
                args.json,
                fix=args.setup_command in {"repair", "completions"},
                dry_run=args.dry_run,
                install_completions=args.setup_command == "completions",
            )
        return _repo_enable(args, backend)
    if args.command == "repo":
        if args.repo_command == "status":
            value = {"enabled": backend.repo_enabled, "supported": backend.supported}
            emit_json(value) if args.json else print(
                "enabled" if value["enabled"] else "not enabled"
            )
            return 0 if value["enabled"] else 2
        return _repo_enable(args, backend)
    if args.command == "completion":
        print(completion_script(args.shell), end="")
        return 0

    catalog = load_catalog(args.catalog)
    configure_reference_resolver = getattr(
        backend, "configure_reference_resolver", None
    )
    if configure_reference_resolver is not None:
        configure_reference_resolver(
            InstallReferenceResolver(
                blackarch=catalog,
                arch=bundled_arch_catalog(),
            )
        )
    if args.command == "update":
        return _run_primary_update(args, catalog, backend)
    if args.command == "env":
        return _handle_environment(args, catalog, backend)
    if args.command == "maintenance":
        return _handle_maintenance(args, catalog)
    if args.command == "dashboard":
        history = (
            args.history
            or Path.home() / ".local/state/blackforge/dashboard-history.json"
        )
        available_count = None
        if backend.supported and backend.repo_enabled:
            try:
                available_count = len(backend.available_packages())
            except BackendError:
                available_count = None
        value = build_dashboard(
            args.path,
            catalog,
            load_bundled_maintenance(),
            history_path=history,
            record=args.record and not args.dry_run,
            write=not args.dry_run,
            available_count=available_count,
        )
        if args.json:
            emit_json({**value, "saved": not args.dry_run})
        else:
            print(
                ("Would build" if args.dry_run else "Built")
                + f" dashboard: {args.path}"
            )
        return 0
    if args.command == "integration":
        if args.integration_command == "systemd":
            if args.dry_run:
                value = {
                    "service": str(args.path / "blackforge-update.service"),
                    "timer": str(args.path / "blackforge-update.timer"),
                    "saved": False,
                }
            else:
                executable = shutil.which("blackforge") or str(Path(sys.argv[0]).resolve())
                service, timer = write_systemd_units(
                    args.path,
                    executable=executable,
                )
                value = {"service": str(service), "timer": str(timer), "saved": True}
            if args.json:
                emit_json(value)
            else:
                table(
                    ["File", "Path"],
                    (("service", value["service"]), ("timer", value["timer"])),
                )
                print(
                    "Enable manually after review: systemctl --user enable --now blackforge-update.timer"
                )
            return 0
        emit_json(packagekit_status(backend, catalog, bundled_arch_catalog()))
        return 0
    if args.command == "tui":
        controller = _build_install_center_controller(catalog, backend)
        state = run_install_center(controller)
        result = state.result
        if result is None or result.kind in {"workspace", "export", "setup"}:
            return 0
        if result.kind == "cancelled":
            return 1
        if result.operation is None:
            return 0
        if result.operation.status in {"completed", "preview"}:
            return 0
        if result.operation.status in {"drifted", "diverged", "needs-review"}:
            return 3
        return 1
    if args.command == "list":
        tools: list = []
        if args.source in {"all", "blackarch"}:
            if args.category and args.category not in catalog.categories:
                blackarch_tools = []
            else:
                blackarch_tools = (
                    catalog.categories[args.category]
                    if args.category
                    else catalog.tools
                )
            tools.extend(blackarch_tools)
        if args.source in {"all", "arch"}:
            try:
                tools.extend(list_arch_tools(category=args.category))
            except SourceError:
                if args.source == "arch":
                    raise
        if args.category and not tools:
            raise CatalogError(f"Unknown or empty category: {args.category}")
        _display_tools(tools[: args.limit], args.json)
        return 0
    if args.command == "names":
        prefix = args.prefix.casefold()
        if args.categories:
            values = [
                *catalog.categories,
                *bundled_arch_catalog().categories,
            ]
        else:
            tools = (
                catalog.categories.get(args.category, [])
                if args.category
                else catalog.tools
            )
            arch_tools = (
                list_arch_tools(category=args.category)
                if args.category in bundled_arch_catalog().categories
                else ([] if args.category else list_arch_tools())
            )
            if (
                args.category
                and args.category not in catalog.categories
                and args.category not in bundled_arch_catalog().categories
            ):
                raise CatalogError(f"Unknown category: {args.category}")
            values = [tool.name for tool in tools]
            values.extend(tool.name for tool in arch_tools)
        for value in values:
            if value.casefold().startswith(prefix):
                print(value)
        return 0
    if args.command == "search":
        query = " ".join(args.query)
        if (
            args.category
            and args.category not in catalog.categories
            and args.category not in bundled_arch_catalog().categories
        ):
            raise CatalogError(f"Unknown category: {args.category}")
        if args.source == "aur-metadata":
            if not query:
                raise CatalogError("A search query is required for AUR metadata")
            values = search_aur(query, limit=args.limit)
            payload = [
                {
                    **item,
                    "identity": f"aur-metadata:{item['name']}",
                    "source": "AUR metadata only",
                    "installable": False,
                }
                for item in values
            ]
            if args.json:
                emit_json(payload)
            else:
                table(
                    ["Name", "Version", "Source", "Installable", "Description"],
                    (
                        (
                            item["name"],
                            item["version"],
                            item["source"],
                            "no",
                            item["description"],
                        )
                        for item in payload
                    ),
                )
            return 0 if payload else 1
        filters = {
            key: value
            for key, value in (
                (
                    "source",
                    "official-arch" if args.source == "arch" else args.source,
                ),
                ("category", args.category or "all"),
                ("installed", args.installed),
                ("available", args.available),
                ("maintenance", args.maintenance),
            )
            if value != "all"
        }
        controller = _build_install_center_controller(catalog, backend)
        candidates = list(controller.services.search(query, filters))[: args.limit]
        payload = [
            {
                "name": item.name,
                "identity": item.identity,
                "version": item.version or "",
                "source": (
                    f"Arch/{item.repository}"
                    if item.source == "official-arch"
                    else "BlackArch"
                ),
                "source_id": item.source,
                "repository": item.repository,
                "package_target": f"{item.repository}/{item.name}",
                "category": ", ".join(item.categories),
                "description": item.description,
                "installed": item.installed,
                "available": item.available,
                "maintenance": item.maintenance_status,
                "maintenance_freshness": item.maintenance_freshness,
                "maintenance_checked_at": item.maintenance_checked_at,
                "installable": item.installable,
            }
            for item in candidates
        ]
        if args.json:
            emit_json(payload)
        else:
            table(
                [
                    "Identity",
                    "Version",
                    "Installed",
                    "Available",
                    "Maintenance",
                    "Description",
                ],
                (
                    (
                        item["identity"],
                        item["version"],
                        _boolean_filter(item["installed"]),
                        _boolean_filter(item["available"]),
                        (
                            f"{item['maintenance']} / "
                            f"{item['maintenance_freshness']} "
                            f"(checked "
                            f"{item['maintenance_checked_at'] or 'unknown'})"
                        ),
                        item["description"],
                    )
                    for item in payload
                ),
            )
        return 0 if payload else 1
    if args.command in {"show", "info"}:
        return _show_tool_info(args.name, catalog, backend, args.json)
    if args.command == "categories":
        values: list[dict[str, object]] = []
        if args.source in {"all", "blackarch"}:
            values.extend(
                {
                    "source": "BlackArch",
                    "category": name,
                    "tools": len(tools),
                }
                for name, tools in catalog.categories.items()
            )
        if args.source in {"all", "arch"}:
            values.extend(
                {
                    "source": "Arch",
                    "category": name,
                    "tools": len(tools),
                }
                for name, tools in bundled_arch_catalog().categories.items()
            )
        if args.json:
            emit_json(values)
        else:
            table(
                ["Source", "Category", "Tools"],
                ((item["source"], item["category"], item["tools"]) for item in values),
            )
        return 0
    if args.command == "doctor":
        return _doctor(
            backend,
            catalog,
            args.json,
            fix=args.fix,
            dry_run=args.dry_run,
            install_completions=args.install_completions,
        )
    if args.command in {"status", "check"}:
        if not args.names and not args.all:
            raise CatalogError("Provide package names or use --all")
        tools = catalog.tools if args.all else resolve_names(catalog, args.names)
        if args.remote or args.repo_db:
            if args.executables:
                raise CatalogError(
                    "--executables requires local pacman, not --remote/--repo-db"
                )
            snapshot = (
                read_repository_database(args.repo_db)
                if args.repo_db
                else download_repository_database(REPOSITORY_DB_URL)
            )
            audit = audit_repository_snapshot(tools, snapshot)
        else:
            audit = audit_tools(tools, backend, check_executables=args.executables)
        payload = audit.to_dict()
        if args.output and not args.dry_run:
            atomic_write_json(args.output, payload)
        if args.json:
            emit_json(payload)
        else:
            table(
                ["Package", "Status", "Catalog", "Repository", "Installed", "Note"],
                (
                    (
                        state.name,
                        state.status,
                        state.catalog_version,
                        state.repository_version or "-",
                        state.installed_version or "-",
                        state.note,
                    )
                    for state in audit.states
                ),
            )
            print(
                "\nSummary: "
                + ", ".join(f"{key}={value}" for key, value in audit.counts.items())
            )
        return audit.exit_code
    if args.command in {"install", "get", "add"}:
        return _run_install(args, catalog, backend)
    if args.command in {"remove", "rm", "uninstall"}:
        names = _resolve_removal_names(catalog, args.names)
        if _supports_plan_v2(backend) and backend.supported:
            if not args.dry_run:
                installed = backend.installed_packages()
                missing = [name for name in names if name not in installed]
                if missing:
                    raise BackendError(
                        "Package is not installed: " + ", ".join(missing)
                    )
            return _execute_primary_plan(
                "remove",
                [_v2_reference(reference) for reference in args.names],
                backend,
                OperationOptions(
                    dry_run=args.dry_run,
                    assume_yes=args.yes,
                    snapshot_policy=getattr(args, "snapshot_policy", "off"),
                    purge=args.purge,
                ),
                as_json=args.json,
            )
        plan = plan_remove(
            names,
            backend=backend if backend.supported else None,
            assume_yes=args.yes,
            purge=args.purge,
        )
        if args.dry_run:
            _display_plan(plan, args.json)
            return 0
        backend.require_supported()
        installed = backend.installed_packages()
        missing = [name for name in names if name not in installed]
        if missing:
            raise BackendError("Package is not installed: " + ", ".join(missing))
        _display_plan(plan, False)
        if not args.yes and not _confirm(f"Remove {len(names)} package(s)?"):
            print("Cancelled.")
            return 1
        return _recorded_package_operation(
            backend,
            "remove",
            args.names,
            lambda: backend.remove(names, purge=args.purge),
            purge=args.purge,
            snapshot_policy=getattr(args, "snapshot_policy", "off"),
        )
    if args.command == "upgrade":
        targets = _resolve_package_targets(catalog, args.names) if args.names else []
        if _supports_plan_v2(backend) and backend.supported:
            return _execute_primary_plan(
                "upgrade",
                [_v2_reference(target) for target in targets],
                backend,
                OperationOptions(
                    dry_run=args.dry_run,
                    assume_yes=args.yes,
                    snapshot_policy=(
                        "required" if getattr(args, "snapshot", False) else "off"
                    ),
                ),
                as_json=args.json,
            )
        plan = plan_upgrade(
            targets,
            backend=backend if backend.supported else None,
            assume_yes=args.yes,
        )
        if args.dry_run:
            _display_plan(plan, args.json)
            return 0
        backend.require_supported()
        _display_plan(plan, False)
        if not args.yes and not _confirm(
            "Upgrade selected packages?" if args.names else "Run a full system upgrade?"
        ):
            print("Cancelled.")
            return 1
        if not targets:
            return _recorded_package_operation(
                backend,
                "upgrade",
                (),
                lambda: backend.upgrade(),
                snapshot_policy=(
                    "required" if getattr(args, "snapshot", False) else "off"
                ),
            )
        return _recorded_package_operation(
            backend,
            "upgrade",
            targets,
            lambda: backend.upgrade(targets),
            snapshot_policy=(
                "required" if getattr(args, "snapshot", False) else "off"
            ),
        )
    if args.command == "profile":
        if args.profile_command == "create":
            targets = _resolve_package_targets(catalog, args.packages)
            if not args.dry_run:
                write_profile(args.path, args.name or args.path.stem, targets)
            print(
                f"Would save {len(targets)} packages to {args.path}"
                if args.dry_run
                else f"Saved {len(targets)} packages to {args.path}"
            )
            return 0
        name, packages = read_profile(args.path)
        targets = _resolve_package_targets(catalog, packages)
        if args.profile_command == "show":
            payload = {"name": name, "packages": targets}
            if args.json:
                emit_json(payload)
            else:
                table(
                    ["Profile", "Package target"],
                    ((name, target) for target in targets),
                )
            return 0
        install_args = argparse.Namespace(**vars(args))
        install_args.names = []
        install_args.category = None
        install_args.profile = args.path
        install_args.setup_repo = False
        return _run_install(install_args, catalog, backend)
    if args.command == "export":
        if not args.dry_run:
            if args.format == "json":
                catalog.write(args.path)
            else:
                handle = io.StringIO(newline="")
                writer = csv.DictWriter(
                    handle,
                    fieldnames=[
                        "name",
                        "version",
                        "description",
                        "category",
                        "website",
                    ],
                )
                writer.writeheader()
                writer.writerows(tool.to_dict() for tool in catalog.tools)
                atomic_write_text(args.path, handle.getvalue())
        print(
            f"Would export {len(catalog.tools)} tools to {args.path}"
            if args.dry_run
            else f"Exported {len(catalog.tools)} tools to {args.path}"
        )
        return 0
    if args.command == "interactive":
        return _interactive(catalog, backend, args)
    parser.error("Unknown command")
    return 2


def main() -> None:
    try:
        raise SystemExit(run())
    except (
        AurError,
        BackendError,
        CatalogError,
        CommunityPresetError,
        DashboardError,
        DoctorRepairError,
        EnvironmentFileError,
        HistoryError,
        LockfileError,
        MaintenanceError,
        MirrorError,
        PlannerError,
        PresetError,
        ProfileError,
        RepositoryError,
        SecurityAuditError,
        SelfUpdateError,
        SnapshotError,
        SourceError,
        TransactionError,
        TuiError,
        UpdateError,
        WorkspaceError,
    ) as exc:
        error(str(exc))
        raise SystemExit(2) from exc
    except KeyboardInterrupt:
        error("cancelled")
        raise SystemExit(130) from None
    except BrokenPipeError:
        try:
            sys.stdout.close()
        finally:
            raise SystemExit(0) from None
    except OSError as exc:
        error(f"operating system error: {exc}")
        raise SystemExit(2) from exc
