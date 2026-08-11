# What “working” means

Running every security tool automatically is neither safe nor technically
meaningful. Some tools need special hardware, a graphical desktop, licensed
data, root access, credentials, a lab target, or a long-running service.

BlackForge therefore reports observable layers:

| Evidence layer | What BlackForge may claim | What it must not claim |
| --- | --- | --- |
| Catalog metadata | A reviewed source published a name, description, version, or project URL. | The package downloads, installs, or runs. |
| Repository availability | A package exists in one exact signed repository snapshot. | Every mirror or architecture currently has it. |
| Download | Pacman resolved and fetched the signed archive into an isolated cache. | The package installed or its programs work. |
| Installation | Pacman records the package and version in the local database. | A service, GUI, device, credential, or assessment works. |
| File | Pacman-declared executable paths exist and have executable mode. | Launching the program is safe or successful. |
| Maintenance | A dated upstream activity source was observed. | Runtime quality, security, or future support. |
| Runtime | Not automatically tested by BlackForge. | Any runtime success statement. |

Plan v2 records available metadata, download, installation, file-list, and
signature-policy evidence before confirmation. It never runs a security tool
to manufacture runtime evidence.

| Status | Proven fact |
| --- | --- |
| `available` | The package appears in the locally synced or remotely fetched BlackArch repository database. |
| `installed` | Pacman reports the package as installed. No program was launched. |
| `installed-files-ok` | Installed `/usr/bin` entries declared by the package exist and are executable. No program was launched. |
| `installed-no-cli` | The installed package declares no `/usr/bin` entry. It may be a GUI, library, data, or meta package. |
| `installed-files-missing` | At least one declared `/usr/bin` entry is absent or not executable. |
| `missing-from-repo` | The website lists the package but the live repository database does not. |
| `repo-not-enabled` | Pacman is present, but `[blackarch]` is not configured. |
| `unverified` | The check is running without Arch Linux/pacman. |

For a full current package-availability audit on Arch or BlackArch:

```bash
blackforge --json status --all --output blackforge-audit.json
```

From any operating system, compare all entries with the live official x86_64
repository database:

```bash
blackforge --json status --all --remote --output blackforge-audit.json
```

For installed-file checks:

```bash
blackforge status --all --executables
```

This model deliberately does not call `tool --help`: even “help” flags can
initialize services, touch configuration, require a display, or behave
inconsistently across legacy tools.
